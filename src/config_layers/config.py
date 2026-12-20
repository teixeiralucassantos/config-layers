"""Resolving layers into one validated configuration."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from .schema import MISSING, Schema, Setting, ValidationError
from .sources import Source, unflatten

#: What a secret is replaced with wherever a value is shown.
REDACTED = "<redacted>"


@dataclass(frozen=True)
class Resolution:
    """One setting's final value and where it came from."""

    name: str
    value: Any
    source: str
    raw: Any = None
    overridden: tuple[tuple[str, Any], ...] = ()

    @property
    def was_overridden(self) -> bool:
        return bool(self.overridden)


class Config:
    """A resolved configuration that remembers where each value came from.

    The provenance is the point: "which layer set this?" is the first question
    asked when a setting is wrong in production, and without it the answer is
    a guess.
    """

    def __init__(self, schema: Schema, resolutions: dict[str, Resolution]) -> None:
        self._schema = schema
        self._resolutions = resolutions

    # -- reading ----------------------------------------------------------
    def __getitem__(self, name: str) -> Any:
        try:
            return self._resolutions[name].value
        except KeyError:
            raise KeyError(f"unknown setting: {name}") from None

    def get(self, name: str, fallback: Any = None) -> Any:
        resolution = self._resolutions.get(name)
        return fallback if resolution is None else resolution.value

    def __contains__(self, name: str) -> bool:
        return name in self._resolutions

    def __len__(self) -> int:
        return len(self._resolutions)

    def __iter__(self):
        return iter(self._resolutions)

    def __getattr__(self, name: str) -> Any:
        # Only reached when normal attribute lookup fails, so it cannot shadow
        # a real method.
        underscored = name.replace("_", ".")
        resolutions = self.__dict__.get("_resolutions", {})
        if name in resolutions:
            return resolutions[name].value
        if underscored in resolutions:
            return resolutions[underscored].value
        raise AttributeError(f"no setting named {name!r}")

    def as_dict(self, *, redact: bool = True, nested: bool = False) -> dict[str, Any]:
        secrets = self._schema.secret_names
        flat = {
            name: REDACTED if (redact and name in secrets) else resolution.value
            for name, resolution in self._resolutions.items()
        }
        return unflatten(flat) if nested else flat

    # -- provenance ---------------------------------------------------------
    def source_of(self, name: str) -> str:
        try:
            return self._resolutions[name].source
        except KeyError:
            raise KeyError(f"unknown setting: {name}") from None

    def resolution(self, name: str) -> Resolution:
        try:
            return self._resolutions[name]
        except KeyError:
            raise KeyError(f"unknown setting: {name}") from None

    def overridden(self) -> list[Resolution]:
        """Settings that more than one layer supplied."""
        return [r for r in self._resolutions.values() if r.was_overridden]

    def from_source(self, source: str) -> list[str]:
        return sorted(n for n, r in self._resolutions.items() if r.source == source)

    def explain(self, name: str) -> str:
        """Where this value came from and what it beat."""
        resolution = self.resolution(name)
        secret = name in self._schema.secret_names
        shown = REDACTED if secret else repr(resolution.value)
        lines = [f"{name} = {shown}  (from {resolution.source})"]
        for layer, value in resolution.overridden:
            beaten = REDACTED if secret else repr(value)
            lines.append(f"  overrode {beaten} from {layer}")
        return "\n".join(lines)

    def dump(self, *, show_sources: bool = True) -> str:
        """Every setting, its value and its origin, with secrets hidden."""
        secrets = self._schema.secret_names
        width = max((len(n) for n in self._resolutions), default=0)
        lines = []
        for name in sorted(self._resolutions):
            resolution = self._resolutions[name]
            shown = REDACTED if name in secrets else repr(resolution.value)
            origin = f"   [{resolution.source}]" if show_sources else ""
            lines.append(f"{name:<{width}}  {shown}{origin}")
        return "\n".join(lines)

    def diff(self, other: "Config") -> dict[str, tuple[Any, Any]]:
        """Settings whose values differ, for comparing environments."""
        secrets = self._schema.secret_names
        names = set(self._resolutions) | set(other._resolutions)
        changes: dict[str, tuple[Any, Any]] = {}
        for name in sorted(names):
            mine = self.get(name, MISSING)
            theirs = other.get(name, MISSING)
            if mine != theirs:
                if name in secrets:
                    changes[name] = (REDACTED, REDACTED)
                else:
                    changes[name] = (mine, theirs)
        return changes


class ConfigLoader:
    """Collects sources, resolves them by priority, and validates the result."""

    def __init__(self, schema: Schema, sources: Sequence[Source] = ()) -> None:
        self.schema = schema
        self.sources: list[Source] = list(sources)

    def add(self, source: Source) -> "ConfigLoader":
        self.sources.append(source)
        return self

    def __or__(self, source: Source) -> "ConfigLoader":
        return self.add(source)

    def load(self, *, strict: bool = True) -> Config:
        """Resolve every layer into a validated :class:`Config`.

        Lower-priority layers are applied first so that a higher one overrides
        them, and every value a layer supplied is remembered so the winner can
        explain what it beat.

        ``strict`` controls unknown keys: on by default, because a key the
        schema does not know is almost always a typo in the one that matters.
        """
        ordered = sorted(self.sources, key=lambda s: s.priority)

        collected: dict[str, list[tuple[str, Any]]] = {}
        unknown: dict[str, str] = {}

        for source in ordered:
            for name, value in source.load().items():
                if name not in self.schema:
                    unknown[name] = source.name
                    continue
                collected.setdefault(name, []).append((source.name, value))

        problems: list[str] = []
        if strict and unknown:
            for name, origin in sorted(unknown.items()):
                suggestion = self._closest(name)
                hint = f"; did you mean {suggestion!r}?" if suggestion else ""
                problems.append(f"unknown setting {name!r} from {origin}{hint}")

        resolutions: dict[str, Resolution] = {}
        for setting in self.schema:
            layers = collected.get(setting.name, [])
            if not layers:
                if setting.required:
                    problems.append(
                        f"{setting.name}: required, but no source provided it"
                    )
                continue

            origin, raw = layers[-1]
            try:
                value = setting.coerce(raw) if raw is not None else None
            except ValueError as error:
                problems.append(f"{setting.name}: from {origin}: {error}")
                continue

            problems.extend(setting.validate(value))
            resolutions[setting.name] = Resolution(
                name=setting.name,
                value=value,
                source=origin,
                raw=raw,
                overridden=tuple(layers[:-1]),
            )

        if problems:
            raise ValidationError(problems)

        return Config(self.schema, resolutions)

    def _closest(self, name: str) -> str | None:
        """The declared name most similar to ``name``, if any is close."""
        import difflib

        matches = difflib.get_close_matches(name, list(self.schema.settings), n=1, cutoff=0.7)
        return matches[0] if matches else None


def load(
    schema: Schema,
    *sources: Source,
    strict: bool = True,
) -> Config:
    """Build a loader from ``sources`` and resolve it in one call.

    >>> from config_layers import DictSource, Kind, Setting
    >>> schema = Schema.of(Setting("port", Kind.INTEGER, default=8080))
    >>> load(schema, DictSource({"port": "9000"}))["port"]
    9000
    """
    from .sources import Defaults

    loader = ConfigLoader(schema, [Defaults(schema), *sources])
    return loader.load(strict=strict)
