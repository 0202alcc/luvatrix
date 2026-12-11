"""Figma variable snapshot parsing and id-keyed resolution.

Consumes Alec's refreshed variables snapshot (read-only Plugin API
extraction: `get_variableByIdAsync`/`getVariableCollectionByIdAsync` from
the 'Design system | v1.1' library; the file itself has no local
variables) and resolves prototype variables for the interaction engine:

- Refs are keyed on full ids (`VariableID:<key>/<a>:<b>`); short refs
  (`<key>/<a>`) resolve through the snapshot's ``refIndex``.
- Each collection selects a mode (its default initially; the Theme
  collection switches Light/Dark).
- Values that are aliases resolve dynamically through the target
  variable's selected mode, with the ``alias + opacityPercent`` shape
  applying ``alpha = target_alpha * opacity_percent / 100``. When an
  alias target is absent from the snapshot (not referenced anywhere),
  resolution falls back to the snapshot's pre-resolved value.
- Colors parse as float 0-1 channels and render as token-style hex
  (uppercase, 8-digit when alpha < 1), matching figma-tokens.

The snapshot lives outside this repository (agent store); the parser
accepts plain JSON mappings, so tests run on trimmed fixtures with the
same schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .figma_document import RGBA, _channel_byte

__all__ = [
    "FigmaVariableError",
    "ResolvedVariable",
    "Variable",
    "VariableCollection",
    "VariableModeValue",
    "VariableSnapshot",
    "VariableStore",
    "parse_variable_snapshot",
]

_VARIABLE_PREFIX = "VariableID:"
_MAX_CHAIN_DEPTH = 8


class FigmaVariableError(ValueError):
    """Raised for unknown variable refs, modes, or malformed snapshots."""


@dataclass(frozen=True)
class VariableModeValue:
    mode_id: str
    mode_name: str
    literal: float | str | None = None
    color: RGBA | None = None
    alias_id: str | None = None
    alias_name: str | None = None
    alias_collection: str | None = None
    alias_opacity_percent: float | None = None
    chain: tuple[str, ...] = ()


@dataclass(frozen=True)
class Variable:
    id: str
    ref_id: str
    name: str
    resolved_type: str  # FLOAT | COLOR | STRING
    collection_id: str
    collection_name: str
    values_by_mode: Mapping[str, VariableModeValue]


@dataclass(frozen=True)
class VariableCollection:
    id: str
    name: str
    default_mode_id: str
    modes: tuple[tuple[str, str], ...]  # (mode_id, mode_name)


@dataclass(frozen=True)
class VariableSnapshot:
    variables: Mapping[str, Variable]
    collections: Mapping[str, VariableCollection]
    ref_index: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class ResolvedVariable:
    value: float | str | None = None
    color: RGBA | None = None
    hex_color: str | None = None
    chain: tuple[str, ...] = ()


def _hex_color(color: RGBA) -> str:
    base = f"#{_channel_byte(color.r):02X}{_channel_byte(color.g):02X}{_channel_byte(color.b):02X}"
    if color.a >= 1.0:
        return base
    return f"{base}{_channel_byte(color.a):02X}"


def _parse_rgba(value: Any) -> RGBA:
    if not isinstance(value, Mapping) or not all(k in value for k in ("r", "g", "b")):
        raise FigmaVariableError(f"color value must be an object with r/g/b channels: {value!r}")
    return RGBA(
        r=float(value["r"]),
        g=float(value["g"]),
        b=float(value["b"]),
        a=float(value.get("a", 1.0)),
    )


def _parse_mode_value(mode_id: str, entry: Any) -> VariableModeValue:
    if not isinstance(entry, Mapping):
        raise FigmaVariableError(f"valuesByMode[{mode_id}] must be an object")
    mode_name = str(entry.get("modeName", ""))
    alias = entry.get("alias")
    alias_id = alias_name = alias_collection = None
    alias_opacity: float | None = None
    if isinstance(alias, Mapping):
        alias_id = str(alias.get("id") or "") or None
        alias_name = str(alias.get("name") or "") or None
        alias_collection = str(alias.get("collection") or "") or None
        if isinstance(alias.get("opacityPercent"), (int, float)):
            alias_opacity = float(alias["opacityPercent"])
    literal: float | str | None = None
    color: RGBA | None = None
    raw_value = entry.get("value")
    if isinstance(raw_value, Mapping):
        color = _parse_rgba(raw_value)
    elif isinstance(raw_value, bool):
        raise FigmaVariableError("boolean variable values are not supported")
    elif raw_value is not None:
        literal = raw_value
    chain: tuple[str, ...] = ()
    resolved = entry.get("resolved")
    if isinstance(resolved, Mapping):
        if color is None and isinstance(resolved.get("value"), Mapping):
            color = _parse_rgba(resolved["value"])
        raw_chain = resolved.get("chain")
        if isinstance(raw_chain, list):
            chain = tuple(str(item) for item in raw_chain)
        if literal is None and color is None and not isinstance(resolved.get("value"), Mapping):
            literal = resolved.get("value")
    if color is None and literal is None and alias_id is None:
        raise FigmaVariableError(f"valuesByMode[{mode_id}] carries no value")
    return VariableModeValue(
        mode_id=mode_id,
        mode_name=mode_name,
        literal=literal,
        color=color,
        alias_id=alias_id,
        alias_name=alias_name,
        alias_collection=alias_collection,
        alias_opacity_percent=alias_opacity,
        chain=chain,
    )


def _parse_variable(var_id: str, var: Any) -> Variable:
    if not isinstance(var, Mapping):
        raise FigmaVariableError(f"variable `{var_id}` must be an object")
    collection = var.get("collection")
    if not isinstance(collection, Mapping):
        raise FigmaVariableError(f"variable `{var_id}` requires a collection object")
    raw_values = var.get("valuesByMode")
    if not isinstance(raw_values, Mapping) or not raw_values:
        raise FigmaVariableError(f"variable `{var_id}` requires a valuesByMode object")
    values = {str(mode): _parse_mode_value(str(mode), entry) for mode, entry in raw_values.items()}
    return Variable(
        id=var_id,
        ref_id=str(var.get("refId", "")),
        name=str(var.get("name", "")),
        resolved_type=str(var.get("resolvedType", "")),
        collection_id=str(collection.get("id", "")),
        collection_name=str(collection.get("name", "")),
        values_by_mode=values,
    )


def parse_variable_snapshot(data: Any) -> VariableSnapshot:
    """Parse the refreshed variables snapshot into a typed registry."""
    if not isinstance(data, Mapping):
        raise FigmaVariableError("variable snapshot must be a JSON object")

    variables: dict[str, Variable] = {}
    for group in ("variables", "aliasTargets"):
        raw_group = data.get(group)
        if raw_group is None:
            continue
        if not isinstance(raw_group, Mapping):
            raise FigmaVariableError(f"`{group}` must be a JSON object")
        for var_id, var in raw_group.items():
            variables[str(var_id)] = _parse_variable(str(var_id), var)

    collections: dict[str, VariableCollection] = {}
    raw_collections = data.get("collections")
    if raw_collections is not None:
        if not isinstance(raw_collections, Mapping):
            raise FigmaVariableError("`collections` must be a JSON object")
        for coll_id, coll in raw_collections.items():
            if not isinstance(coll, Mapping):
                raise FigmaVariableError(f"collection `{coll_id}` must be an object")
            raw_modes = coll.get("modes")
            if not isinstance(raw_modes, list):
                raise FigmaVariableError(f"collection `{coll_id}` requires modes")
            modes = tuple(
                (str(mode.get("modeId", "")), str(mode.get("name", "")))
                for mode in raw_modes
                if isinstance(mode, Mapping)
            )
            default_mode = coll.get("defaultModeId")
            if not isinstance(default_mode, str) or not default_mode:
                raise FigmaVariableError(f"collection `{coll_id}` requires a defaultModeId")
            collections[str(coll_id)] = VariableCollection(
                id=str(coll_id),
                name=str(coll.get("name", "")),
                default_mode_id=default_mode,
                modes=modes,
            )

    ref_index: dict[str, tuple[str, ...]] = {}
    raw_refs = data.get("refIndex")
    if raw_refs is not None:
        if not isinstance(raw_refs, Mapping):
            raise FigmaVariableError("`refIndex` must be a JSON object")
        for short, fulls in raw_refs.items():
            if isinstance(fulls, list):
                ref_index[str(short)] = tuple(str(full) for full in fulls)

    return VariableSnapshot(
        variables=variables,
        collections=collections,
        ref_index=ref_index,
    )


class VariableStore:
    """Resolves variable refs against a parsed snapshot with mode selection."""

    def __init__(self, snapshot: VariableSnapshot) -> None:
        self._snapshot = snapshot
        self._selected_modes: dict[str, str] = {
            coll.id: coll.default_mode_id for coll in snapshot.collections.values()
        }

    @property
    def snapshot(self) -> VariableSnapshot:
        return self._snapshot

    # ── ref normalization ──────────────────────────────────────────────────

    def normalize(self, ref: str) -> tuple[str, ...]:
        """Full ids for a ref: the full id itself, or refIndex matches."""
        ref = str(ref).strip()
        if ref.startswith(_VARIABLE_PREFIX):
            return (ref,) if ref in self._snapshot.variables else ()
        return tuple(self._snapshot.ref_index.get(ref, ()))

    def normalize_first(self, ref: str) -> str:
        full_ids = self.normalize(ref)
        if not full_ids:
            raise FigmaVariableError(f"unknown variable ref `{ref}`")
        return full_ids[0]

    # ── mode selection ────────────────────────────────────────────────────

    def mode(self, collection: str) -> tuple[str, str]:
        coll = self._collection(collection)
        mode_id = self._selected_modes.get(coll.id, coll.default_mode_id)
        for candidate_id, candidate_name in coll.modes:
            if candidate_id == mode_id:
                return (mode_id, candidate_name)
        return (mode_id, "")

    def set_mode(self, collection: str, mode: str) -> None:
        coll = self._collection(collection)
        for mode_id, mode_name in coll.modes:
            if mode in (mode_id, mode_name):
                self._selected_modes[coll.id] = mode_id
                return
        raise FigmaVariableError(f"unknown mode `{mode}` for collection `{coll.name}`")

    def _collection(self, collection: str) -> VariableCollection:
        collection = str(collection).strip()
        if collection in self._snapshot.collections:
            return self._snapshot.collections[collection]
        for coll in self._snapshot.collections.values():
            if coll.name == collection or coll.id == collection:
                return coll
        raise FigmaVariableError(f"unknown variable collection `{collection}`")

    # ── resolution ────────────────────────────────────────────────────────

    def resolve(self, ref: str, *, _depth: int = 0) -> ResolvedVariable:
        full_id = self.normalize_first(ref)
        variable = self._snapshot.variables[full_id]
        entry = self._entry_for_selected_mode(variable)
        return self._resolve_entry(variable, entry, _depth)

    def hex_color(self, ref: str) -> str:
        resolved = self.resolve(ref)
        if resolved.hex_color is None:
            raise FigmaVariableError(f"variable `{ref}` does not resolve to a color")
        return resolved.hex_color

    def number(self, ref: str) -> float:
        resolved = self.resolve(ref)
        if not isinstance(resolved.value, (int, float)) or isinstance(resolved.value, bool):
            raise FigmaVariableError(f"variable `{ref}` does not resolve to a number")
        return float(resolved.value)

    def string(self, ref: str) -> str:
        resolved = self.resolve(ref)
        if not isinstance(resolved.value, str):
            raise FigmaVariableError(f"variable `{ref}` does not resolve to a string")
        return resolved.value

    # ── internals ─────────────────────────────────────────────────────────

    def _entry_for_selected_mode(self, variable: Variable) -> VariableModeValue:
        mode_id = self._selected_modes.get(variable.collection_id)
        if mode_id is not None and mode_id in variable.values_by_mode:
            return variable.values_by_mode[mode_id]
        coll = self._snapshot.collections.get(variable.collection_id)
        default_mode = coll.default_mode_id if coll is not None else None
        if default_mode is not None and default_mode in variable.values_by_mode:
            return variable.values_by_mode[default_mode]
        if variable.values_by_mode:
            first = next(iter(variable.values_by_mode.values()))
            return first
        raise FigmaVariableError(f"variable `{variable.id}` has no resolvable mode value")

    def _resolve_entry(self, variable: Variable, entry: VariableModeValue, depth: int) -> ResolvedVariable:
        if depth > _MAX_CHAIN_DEPTH:
            raise FigmaVariableError(f"variable alias chain too deep at `{variable.id}`")

        if entry.alias_id is not None:
            target = self._snapshot.variables.get(entry.alias_id)
            if target is not None:
                target_entry = self._entry_for_selected_mode(target)
                target_resolved = self._resolve_entry(target, target_entry, depth + 1)
                chain = (entry.alias_name,) + target_resolved.chain if entry.alias_name else target_resolved.chain
                color = target_resolved.color
                if color is not None and entry.alias_opacity_percent is not None:
                    color = RGBA(
                        r=color.r,
                        g=color.g,
                        b=color.b,
                        a=max(0.0, min(1.0, color.a * entry.alias_opacity_percent / 100.0)),
                    )
                    return ResolvedVariable(color=color, hex_color=_hex_color(color), chain=chain)
                if color is not None:
                    return ResolvedVariable(color=color, hex_color=target_resolved.hex_color, chain=chain)
                return ResolvedVariable(value=target_resolved.value, chain=chain)
            # Alias target not in the snapshot: fall back to the
            # pre-resolved value captured with the snapshot's modes.
            if entry.color is not None:
                return ResolvedVariable(color=entry.color, hex_color=_hex_color(entry.color), chain=entry.chain)
            if entry.literal is not None:
                return ResolvedVariable(value=entry.literal, chain=entry.chain)
            raise FigmaVariableError(
                f"variable `{variable.id}` aliases `{entry.alias_id}` which is absent from the snapshot"
            )

        if entry.color is not None:
            return ResolvedVariable(color=entry.color, hex_color=_hex_color(entry.color), chain=entry.chain)
        if entry.literal is not None:
            return ResolvedVariable(value=entry.literal, chain=entry.chain)
        raise FigmaVariableError(f"variable `{variable.id}` mode `{entry.mode_id}` has no value")