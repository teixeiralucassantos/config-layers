"""Declaring what settings exist, what they mean, and what is valid."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

#: Sentinel distinguishing "no default" from "default is None". A setting with
#: no default is required; one defaulting to None is optional.
class _Missing:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<missing>"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


class ValidationError(ValueError):
    """Raised when a value does not satisfy its setting.

    Carries every problem found, not just the first: a deployment with three
    bad settings should learn all three at once.
    """

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        joined = "\n  ".join(self.problems)
        super().__init__(f"{len(self.problems)} configuration problem(s):\n  {joined}")


_TRUE = frozenset({"1", "true", "t", "yes", "y", "on", "sim"})
_FALSE = frozenset({"0", "false", "f", "no", "n", "off", "nao", "não"})

_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s*$", re.IGNORECASE)
_DURATION_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0, None: 1.0}

_SIZE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(b|kb|mb|gb|tb|kib|mib|gib|tib)?\s*$", re.IGNORECASE)
_SIZE_UNITS = {
    "b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3, "tb": 1000**4,
    "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4, None: 1,
}


def parse_bool(value: Any) -> bool:
    """Coerce to a boolean, refusing anything ambiguous.

    Python's own truthiness makes the string ``"false"`` true, which turns a
    disabled feature on. Only the listed spellings are accepted.
    """
    if isinstance(value, bool):
        return value
    text = str(value).strip().casefold()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ValueError(f"{value!r} is not a boolean; use one of {sorted(_TRUE | _FALSE)}")


def parse_duration(value: Any) -> float:
    """Seconds from a number or a suffixed string such as ``30s`` or ``5m``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = _DURATION.match(str(value))
    if not match:
        raise ValueError(f"{value!r} is not a duration; try '30s', '5m' or '1h'")
    amount, unit = match.group(1), (match.group(2) or "").lower() or None
    return float(amount) * _DURATION_UNITS[unit]


def parse_size(value: Any) -> int:
    """Bytes from a number or a suffixed string such as ``10MB`` or ``512KiB``.

    Decimal and binary suffixes are distinguished: ``1KB`` is 1000 bytes and
    ``1KiB`` is 1024, because conflating them is how disk budgets drift.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    match = _SIZE.match(str(value))
    if not match:
        raise ValueError(f"{value!r} is not a size; try '10MB' or '512KiB'")
    amount, unit = match.group(1), (match.group(2) or "").lower() or None
    return int(float(amount) * _SIZE_UNITS[unit])


def parse_list(value: Any, *, separator: str = ",") -> list[str]:
    """A list from a sequence or a separated string."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    text = str(value).strip()
    if not text:
        return []
    return [piece.strip() for piece in text.split(separator) if piece.strip()]


def parse_int(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is a boolean, not an integer")
    if isinstance(value, int):
        return value
    text = str(value).strip().replace("_", "")
    try:
        return int(text)
    except ValueError:
        # Accept a whole float like "5.0" but refuse one that would be cut.
        try:
            number = float(text)
        except ValueError:
            raise ValueError(f"{value!r} is not an integer") from None
        if number != int(number):
            raise ValueError(f"{value!r} is not a whole number") from None
        return int(number)


def parse_float(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{value!r} is a boolean, not a number")
    try:
        return float(str(value).strip().replace("_", ""))
    except ValueError:
        raise ValueError(f"{value!r} is not a number") from None


class Kind(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    FLOAT = "float"
    BOOLEAN = "boolean"
    DURATION = "duration"
    SIZE = "size"
    LIST = "list"
    PATH = "path"


_PARSERS: dict[Kind, Callable[[Any], Any]] = {
    Kind.STRING: lambda v: str(v),
    Kind.INTEGER: parse_int,
    Kind.FLOAT: parse_float,
    Kind.BOOLEAN: parse_bool,
    Kind.DURATION: parse_duration,
    Kind.SIZE: parse_size,
    Kind.LIST: parse_list,
    Kind.PATH: lambda v: str(v),
}


@dataclass(frozen=True)
class Setting:
    """One configurable value: its type, default, bounds and documentation."""

    name: str
    kind: Kind = Kind.STRING
    default: Any = MISSING
    help: str = ""
    choices: tuple[Any, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    #: Never shown in a dump or a diff. A password printed into a log is a
    #: leak regardless of how careful the rest of the system is.
    secret: bool = False
    #: Extra check returning an error message, or None when the value is fine.
    validator: Callable[[Any], str | None] | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("a setting must have a name")
        if self.minimum is not None and self.maximum is not None:
            if self.minimum > self.maximum:
                raise ValueError(f"{self.name}: minimum exceeds maximum")
        if self.default is not MISSING and self.default is not None:
            # Fail at declaration, not at the first deployment that reads it.
            try:
                self.coerce(self.default)
            except ValueError as error:
                raise ValueError(f"{self.name}: invalid default: {error}") from None

    @property
    def required(self) -> bool:
        return self.default is MISSING

    @property
    def env_name(self) -> str:
        return self.name.upper().replace(".", "_").replace("-", "_")

    def coerce(self, value: Any) -> Any:
        """Convert ``value`` to this setting's type, raising on nonsense."""
        return _PARSERS[self.kind](value)

    def validate(self, value: Any) -> list[str]:
        """Every problem with ``value``, as messages."""
        problems: list[str] = []

        if self.choices is not None and value not in self.choices:
            problems.append(
                f"{self.name}: {value!r} is not one of {list(self.choices)}"
            )

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if self.minimum is not None and value < self.minimum:
                problems.append(f"{self.name}: {value} is below the minimum {self.minimum}")
            if self.maximum is not None and value > self.maximum:
                problems.append(f"{self.name}: {value} is above the maximum {self.maximum}")

        if self.validator is not None:
            message = self.validator(value)
            if message:
                problems.append(f"{self.name}: {message}")

        return problems

    def describe(self) -> str:
        parts = [f"{self.name} ({self.kind.value})"]
        if self.required:
            parts.append("required")
        else:
            shown = "<secret>" if self.secret else repr(self.default)
            parts.append(f"default={shown}")
        if self.choices:
            parts.append(f"choices={list(self.choices)}")
        if self.minimum is not None or self.maximum is not None:
            parts.append(f"range=[{self.minimum}, {self.maximum}]")
        line = "  ".join(parts)
        return f"{line}\n    {self.help}" if self.help else line


@dataclass
class Schema:
    """The full set of settings an application understands."""

    settings: dict[str, Setting] = field(default_factory=dict)

    @classmethod
    def of(cls, *settings: Setting) -> "Schema":
        schema = cls()
        for setting in settings:
            schema.add(setting)
        return schema

    def add(self, setting: Setting) -> "Schema":
        if setting.name in self.settings:
            raise ValueError(f"duplicate setting: {setting.name}")
        self.settings[setting.name] = setting
        return self

    def __contains__(self, name: str) -> bool:
        return name in self.settings

    def __len__(self) -> int:
        return len(self.settings)

    def __iter__(self):
        return iter(self.settings.values())

    def get(self, name: str) -> Setting:
        try:
            return self.settings[name]
        except KeyError:
            raise KeyError(f"unknown setting: {name}") from None

    @property
    def required_names(self) -> list[str]:
        return [s.name for s in self.settings.values() if s.required]

    @property
    def secret_names(self) -> frozenset[str]:
        return frozenset(s.name for s in self.settings.values() if s.secret)

    def by_env_name(self) -> dict[str, Setting]:
        return {s.env_name: s for s in self.settings.values()}

    def describe(self) -> str:
        return "\n".join(setting.describe() for setting in self.settings.values())
