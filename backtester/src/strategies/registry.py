"""Discover versioned strategy modules and validate their public parameters."""

from __future__ import annotations

import importlib
import inspect
import math
import os
import pkgutil
import sys
from contextvars import ContextVar
from dataclasses import dataclass, replace
from functools import lru_cache, wraps
from hashlib import sha256
from pathlib import Path
from threading import RLock
from types import ModuleType, UnionType
from typing import (
    Annotated,
    Callable,
    Literal,
    Mapping,
    Union,
    get_args,
    get_origin,
    get_type_hints,
)

from domain.types import StrategyConfig

from strategies.base import StrategyDefinition
from strategies.source_archive import read_sources, reload_sources, retain_examples

SetupPurpose = Literal["sizing", "stop_loss", "take_profit"]
_ALL_SETUP_SOURCES: tuple[SetupPurpose, ...] = get_args(SetupPurpose)


@dataclass(frozen=True)
class ParameterInfo:
    minimum: int | float | None = None
    maximum: int | float | None = None
    exclusive_minimum: bool = False
    exclusive_maximum: bool = False
    choices: tuple[int | float | str, ...] | None = None
    description: str | None = None
    purpose: SetupPurpose | None = None
    display_name: str | None = None
    input_format: Literal["time"] | None = None


@dataclass(frozen=True)
class RegisteredStrategy:
    strategy_id: str
    strategy_version: int
    builder: Callable[..., StrategyDefinition]
    display_name: str | None = None
    validator: Callable[[Mapping[str, object]], None] | None = None
    execution_mode: Literal["targets", "orders"] = "targets"
    provides: tuple[SetupPurpose, ...] = _ALL_SETUP_SOURCES


class InvalidParameterCombinationError(ValueError):
    def __init__(self, fields: tuple[str, ...], message: str) -> None:
        super().__init__(message)
        self.code = "invalid_parameter_combination"
        self.fields = fields


class InvalidStrategyParameterError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.code = "invalid_strategy_parameter"
        self.fields = (field,)


class StrategyVersionUnavailableError(ValueError):
    pass


def reject_combination(*fields: str, message: str) -> None:
    if not fields or not message or "\n" in message:
        raise ValueError("Invalid strategy validator rejection")
    raise InvalidParameterCombinationError(tuple(fields), message)


_REGISTRY: dict[str, RegisteredStrategy] = {}
_DISCOVERED = False
_CAPTURE: ContextVar[dict[str, RegisteredStrategy] | None] = ContextVar(
    "strategy_capture", default=None
)
_IMPORT_LOCK = RLock()


def register_strategy(
    strategy_id: str,
    strategy_version: int = 1,
    *,
    display_name: str | None = None,
    validator: Callable[[Mapping[str, object]], None] | None = None,
    execution_mode: Literal["targets", "orders"] = "targets",
    provides: tuple[SetupPurpose, ...] = _ALL_SETUP_SOURCES,
) -> Callable[[Callable[..., StrategyDefinition]], Callable[..., StrategyDefinition]]:
    def decorate(builder: Callable[..., StrategyDefinition]) -> Callable[..., StrategyDefinition]:
        if not isinstance(strategy_id, str) or not strategy_id.strip():
            raise ValueError("Strategy ID must be a nonempty string")
        if type(strategy_version) is not int or strategy_version <= 0:
            raise ValueError("Strategy identity requires an ID and positive integer version")
        target = _CAPTURE.get()
        if target is None:
            target = _REGISTRY
        if strategy_id in target:
            raise ValueError(f"Duplicate strategy_id {strategy_id!r}")
        if execution_mode not in ("targets", "orders"):
            raise ValueError("Unsupported strategy execution mode")
        if any(source not in _ALL_SETUP_SOURCES for source in provides):
            raise ValueError("Unknown strategy-provided source")

        @wraps(builder)
        def build_definition(*args, **parameters) -> StrategyDefinition:
            return replace(builder(*args, **parameters), provides_sizing="sizing" in provides)

        entry = RegisteredStrategy(
            strategy_id,
            strategy_version,
            build_definition,
            display_name,
            validator,
            execution_mode,
            provides,
        )
        if target is _REGISTRY:
            _validate_registration(entry)
        target[strategy_id] = entry
        return build_definition

    return decorate


def _discover() -> None:
    global _DISCOVERED
    with _IMPORT_LOCK:
        if _DISCOVERED:
            return
        for package_name in ("strategies.examples", "strategies.custom"):
            package = importlib.import_module(package_name)
            for module in pkgutil.iter_modules(package.__path__, package.__name__ + "."):
                if not module.ispkg:
                    importlib.import_module(module.name)
        if "STRATEGY_PRIVATE_DIR" in os.environ:
            examples = []
            for entry in _REGISTRY.values():
                if entry.builder.__module__.startswith("strategies.examples."):
                    path = Path(inspect.getfile(inspect.unwrap(entry.builder)))
                    examples.append(
                        (entry.strategy_id, entry.strategy_version, path.name, path.read_bytes())
                    )
            for identity in retain_examples(examples):
                _REGISTRY.pop(identity, None)
        _DISCOVERED = True


@lru_cache(maxsize=128)
def _load_source(filename: str, source: bytes, *, pinned: bool = False) -> RegisteredStrategy:
    name = "_algotrader_strategy_" + sha256(source).hexdigest()
    module = ModuleType(name)
    module.__file__ = filename
    entries: dict[str, RegisteredStrategy] = {}
    with _IMPORT_LOCK:
        token = _CAPTURE.set(entries)
        sys.modules[name] = module
        try:
            exec(compile(source, filename, "exec", dont_inherit=True), module.__dict__)
        except SystemExit as exc:
            raise ValueError(f"Strategy exited while loading: {exc}") from exc
        finally:
            _CAPTURE.reset(token)
            sys.modules.pop(name, None)
    if len(entries) != 1:
        raise ValueError("Each file must register exactly one strategy")
    entry = next(iter(entries.values()))
    if not pinned:
        _validate_registration(entry)
    return entry


def reload_private_strategies() -> list[str]:
    _discover()
    return reload_sources(
        lambda name, source: _load_source(name, source).strategy_id, set(_REGISTRY)
    )


def _archived_entry(
    row: tuple[str, int, str, bytes], *, pinned: bool = False
) -> RegisteredStrategy:
    _, version, filename, source = row
    return replace(_load_source(filename, source, pinned=pinned), strategy_version=version)


def current_strategy(strategy_id: str) -> RegisteredStrategy:
    _discover()
    if strategy_id in _REGISTRY:
        return _REGISTRY[strategy_id]
    rows = read_sources(strategy_id)
    if rows:
        return _archived_entry(rows[0])
    raise ValueError(f"Unknown strategy_id {strategy_id!r}")


def strategy_catalog() -> list[dict[str, object]]:
    _discover()
    entries = dict(_REGISTRY)
    for row in read_sources():
        if row[0] in entries:
            continue
        try:
            entries[row[0]] = _archived_entry(row)
        except Exception:
            # A private source can lose an import after an engine upgrade.
            continue
    return [
        {
            "strategy_id": entry.strategy_id,
            "strategy_version": entry.strategy_version,
            "display_name": entry.display_name or entry.strategy_id,
            "parameters": _parameter_schema(entry),
            "execution_mode": entry.execution_mode,
            "provides": list(entry.provides),
        }
        for entry in sorted(entries.values(), key=lambda item: item.strategy_id)
    ]


def _validate_registration(entry: RegisteredStrategy) -> None:
    for field in _parameter_schema(entry):
        if field.get("purpose") and field["required"]:
            raise ValueError(
                f"{field['name']} needs a builder default when its {field['purpose']} source "
                "is overridden"
            )


def _parameter_schema(entry: RegisteredStrategy) -> list[dict[str, object]]:
    signature = inspect.signature(entry.builder)
    hints = get_type_hints(inspect.unwrap(entry.builder), include_extras=True)
    schema: list[dict[str, object]] = []
    for parameter in signature.parameters.values():
        kind, nullable, metadata = _parameter_type(parameter, hints.get(parameter.name))
        field: dict[str, object] = {
            "name": parameter.name,
            "type": kind,
            "nullable": nullable,
            "required": parameter.default is inspect.Parameter.empty,
        }
        if parameter.default is not inspect.Parameter.empty:
            field["default"] = parameter.default
        for key, value in (
            ("minimum", metadata.minimum),
            ("maximum", metadata.maximum),
            ("exclusive_minimum", metadata.exclusive_minimum or None),
            ("exclusive_maximum", metadata.exclusive_maximum or None),
            ("choices", list(metadata.choices) if metadata.choices is not None else None),
            ("description", metadata.description),
            ("input_format", metadata.input_format),
            ("display_name", metadata.display_name),
            ("purpose", metadata.purpose),
        ):
            if value is not None:
                field[key] = value
        if "default" in field:
            _validated_value(field, {})
        schema.append(field)
    return schema


def _parameter_type(
    parameter: inspect.Parameter, annotated: object
) -> tuple[str, bool, ParameterInfo]:
    if parameter.kind not in (
        inspect.Parameter.KEYWORD_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        raise ValueError(f"Unsupported parameter kind: {parameter.name}")
    metadata = ParameterInfo()
    if get_origin(annotated) is Annotated:
        annotated, *extras = get_args(annotated)
        if len(extras) != 1 or not isinstance(extras[0], ParameterInfo):
            raise ValueError(f"Unsupported parameter metadata: {parameter.name}")
        metadata = extras[0]
    nullable = False
    if get_origin(annotated) in (UnionType, Union):
        members = get_args(annotated)
        if len(members) != 2 or type(None) not in members:
            raise ValueError(f"Unsupported parameter type: {parameter.name}")
        annotated = next(member for member in members if member is not type(None))
        nullable = True
    if annotated not in (bool, int, float, str):
        raise ValueError(f"Unsupported parameter type: {parameter.name}")
    kind = annotated.__name__
    if kind == "bool" and metadata.choices is not None:
        raise ValueError("Boolean choices are implicit")
    if kind in ("bool", "str") and (metadata.minimum is not None or metadata.maximum is not None):
        raise ValueError(f"Numeric bounds require numeric parameter: {parameter.name}")
    _validate_metadata(parameter.name, kind, metadata)
    return kind, nullable, metadata


def _validate_metadata(name: str, kind: str, metadata: ParameterInfo) -> None:
    if metadata.purpose is not None and metadata.purpose not in _ALL_SETUP_SOURCES:
        raise ValueError(f"Unknown parameter purpose for {name}")
    if metadata.input_format is not None and (kind != "str" or metadata.input_format != "time"):
        raise ValueError(f"Invalid parameter input format for {name}")
    _validate_bounds(name, metadata)
    if metadata.choices is None:
        return
    if not metadata.choices:
        raise ValueError(f"Choices must be nonempty: {name}")
    for choice in metadata.choices:
        if _valid_choice(kind, choice):
            continue
        raise ValueError(f"Invalid choice for parameter: {name}")


def _validate_bounds(name: str, metadata: ParameterInfo) -> None:
    if metadata.exclusive_minimum and metadata.minimum is None:
        raise ValueError(f"Exclusive minimum requires a minimum: {name}")
    if metadata.exclusive_maximum and metadata.maximum is None:
        raise ValueError(f"Exclusive maximum requires a maximum: {name}")
    for bound in (metadata.minimum, metadata.maximum):
        if bound is not None and (
            isinstance(bound, bool)
            or not isinstance(bound, (int, float))
            or not math.isfinite(bound)
        ):
            raise ValueError(f"Invalid numeric bound: {name}")
    if metadata.minimum is not None and metadata.maximum is not None:
        if metadata.minimum > metadata.maximum:
            raise ValueError(f"Minimum exceeds maximum: {name}")


def _valid_choice(kind: str, choice: object) -> bool:
    if kind == "int":
        return type(choice) is int
    if kind == "float":
        return (
            isinstance(choice, (int, float))
            and not isinstance(choice, bool)
            and math.isfinite(choice)
        )
    return kind == "str" and type(choice) is str


def validate_parameters(config: StrategyConfig) -> StrategyConfig:
    entry = current_strategy(config.strategy_id)
    return _validate_entry(config, entry)


def _validate_entry(config: StrategyConfig, entry: RegisteredStrategy) -> StrategyConfig:
    if config.strategy_version is not None and config.strategy_version != entry.strategy_version:
        raise StrategyVersionUnavailableError("strategy_version_unavailable")
    schema = _parameter_schema(entry)
    unknown = set(config.parameters) - {str(field["name"]) for field in schema}
    if unknown:
        names = ", ".join(sorted(unknown))
        raise InvalidStrategyParameterError(
            sorted(unknown)[0],
            f"Invalid parameters for strategy {config.strategy_id!r}: unknown {names}",
        )
    resolved: dict[str, object] = {}
    for field in schema:
        name = str(field["name"])
        try:
            resolved[name] = _validated_value(field, config.parameters)
        except ValueError as exc:
            raise InvalidStrategyParameterError(name, str(exc)) from exc
    if entry.validator is not None:
        try:
            entry.validator(resolved)
        except InvalidParameterCombinationError:
            raise
        except Exception as exc:
            raise RuntimeError("Strategy parameter validator failed") from exc
    return StrategyConfig(entry.strategy_id, resolved, entry.strategy_version)


def validate_parameter_value(field: Mapping[str, object], value: object) -> object:
    """Validate one parameter value against its strategy schema."""
    try:
        return _validated_value(field, {str(field["name"]): value})
    except ValueError as exc:
        raise InvalidStrategyParameterError(str(field["name"]), str(exc)) from exc


def _validated_value(field: Mapping[str, object], provided: Mapping[str, object]) -> object:
    name = str(field["name"])
    if name in provided:
        value = provided[name]
    elif "default" in field:
        value = field["default"]
    else:
        raise ValueError(f"Missing required strategy parameter: {name}")
    kind = field["type"]
    if value is None:
        if not field["nullable"]:
            raise ValueError(f"{name} cannot be null")
        return None
    if kind == "float" and isinstance(value, (int, float)) and not isinstance(value, bool):
        value = float(value)
        if not math.isfinite(value):
            raise ValueError(f"{name} must be finite")
    elif type(value).__name__ != kind:
        raise ValueError(f"{name} must be {kind}")
    _validate_constraints(name, value, field)
    return value


def _validate_constraints(name: str, value: object, field: Mapping[str, object]) -> None:
    minimum = field.get("minimum")
    maximum = field.get("maximum")
    choices = field.get("choices")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(minimum, (int, float)):
            is_below_minimum = (
                value <= minimum if field.get("exclusive_minimum") else value < minimum
            )
            if is_below_minimum:
                phrase = "greater than" if field.get("exclusive_minimum") else "at least"
                raise ValueError(f"{name} must be {phrase} {minimum}")
        if isinstance(maximum, (int, float)):
            is_above_maximum = (
                value >= maximum if field.get("exclusive_maximum") else value > maximum
            )
            if is_above_maximum:
                phrase = "less than" if field.get("exclusive_maximum") else "at most"
                raise ValueError(f"{name} must be {phrase} {maximum}")
    if isinstance(choices, list) and value not in choices:
        raise ValueError(f"{name} must be one of {choices}")


def resolve_strategy_and_parameters(
    config: StrategyConfig,
) -> tuple[StrategyDefinition, StrategyConfig]:
    entry = current_strategy(config.strategy_id)
    resolved = _validate_entry(config, entry)
    return entry.builder(**resolved.parameters), resolved


def resolve_submitted_strategy(config: StrategyConfig) -> StrategyDefinition:
    _discover()
    rows = read_sources(config.strategy_id, config.strategy_version)
    if rows:
        try:
            entry = _archived_entry(rows[0], pinned=True)
        except Exception as exc:
            raise StrategyVersionUnavailableError("strategy_version_unavailable") from exc
    else:
        entry = _REGISTRY.get(config.strategy_id)
        if entry is None:
            raise StrategyVersionUnavailableError("strategy_version_unavailable")
    resolved = _validate_entry(config, entry)
    return entry.builder(**resolved.parameters)


def resolve_strategy(config: StrategyConfig) -> StrategyDefinition:
    strategy, _ = resolve_strategy_and_parameters(config)
    return strategy
