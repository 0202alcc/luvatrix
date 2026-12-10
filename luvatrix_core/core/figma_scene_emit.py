"""Scene-format output mode for Figma authoring (RUST-09).

The codegen-twin emitter: the same doc-model walk
(:func:`luvatrix_core.core.figma_scene.plan_figma_frame`) that feeds the
NATIVE-03 Python app backend feeds this module, but the output is the
runtime-facing scene bundle instead of Python source:

- ``scene.json`` — scene v0 for the compiled frame: the identical node
  stream the emitted Python builders replay (``map_figma_frame_to_scene``
  is the oracle), byte-identical on regeneration.
- ``prototype.json`` — the interaction document in the RUST-06
  ``ScenePrototype`` wire shape: the canvas frame graph with baked
  canvas-coordinate hit nodes, one entry per doc interaction (the full
  engine scope — every trigger, navigation, variable, conditional, and
  URL action — not just the D7 flip subset the Python app seam compiles),
  resolved conditional rules, per-frame variant groups for every
  change_to-reachable instance (re-based onto the inline walk slice so
  composed frames equal the mapped scene), and the initial variant
  selections. The Rust interpreter replays it Python-free.
- ``scene-assets.json`` — the id-referencing asset manifest: which asset
  ids the bundle's image draws reference, and whether each came from the
  #411 icon manifest or the NATIVE-04 baked fallbacks. Payload bytes are
  never inlined (the consumer's asset table hashes them at load, per the
  scene format's id→hash→bytes contract) and fonts never enter the repo
  (decision D3; runtime fonts resolve through ``LUVATRIX_FONT_DIRS``).

Determinism contract: same document in, byte-identical bundle out —
fixed field order matching the Rust struct declarations, floats through
the scene format's canonical ``float()``, and no dict-iteration-order
leaks anywhere.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, replace
from typing import Any, Mapping

from .figma_codegen import compute_bake_assets
from .figma_components import ComponentLibrary, build_component_library
from .figma_document import (
    CanvasNode,
    ConditionalAction,
    FigmaAction,
    FigmaDocument,
    FigmaNode,
    FrameNode,
    InstanceNode,
    NodeAction,
    NodeKind,
    SetVariableAction,
    UrlAction,
)
from .figma_scene import ScenePaint, map_figma_frame_to_scene, plan_figma_frame
from .scene_format import SCENE_FORMAT_VERSION, dumps_document, node_to_dict
from .scene_graph import ClearNode, ImageNode

__all__ = [
    "FigmaSceneBundle",
    "FigmaSceneEmitError",
    "compile_figma_scene",
]

_TRIGGER_WIRE = {
    "ON_CLICK": "on_click",
    "ON_HOVER": "on_hover",
    "ON_PRESS": "on_press",
    "ON_DRAG": "on_drag",
    "MOUSE_ENTER": "mouse_enter",
    "MOUSE_LEAVE": "mouse_leave",
    "ON_KEY_DOWN": "key_down",
    "AFTER_TIMEOUT": "after_timeout",
}

_NAVIGATION_WIRE = {
    "NAVIGATE": "navigate",
    "BACK": "back",
    "SWAP": "swap",
    "OVERLAY": "overlay",
    "CLOSE_OVERLAY": "close_overlay",
    "CLOSE": "close",
    "SCROLL_TO": "scroll_to",
    "CHANGE_TO": "change_to",
}


class FigmaSceneEmitError(ValueError):
    """Raised when the scene emitter refuses to compile a document."""


@dataclass(frozen=True)
class FigmaSceneBundle:
    """Deterministic scene-format compile output for one frame.

    ``digest`` is the regeneration hash golden (sha256 over the three
    bundle texts, in file order); ``scene_frame`` is the mapped frame the
    scene document serializes (the visit-order oracle), for parity
    tooling.
    """

    scene_text: str
    prototype_text: str
    assets_text: str
    scene_frame: Any
    stats: Mapping[str, int]
    warnings: tuple[str, ...]

    @property
    def digest(self) -> str:
        payload = "\0".join((self.scene_text, self.prototype_text, self.assets_text))
        return "SHA256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ── input validation ───────────────────────────────────────────────────────


def _require_root(document: FigmaDocument, frame_id: str) -> FrameNode | InstanceNode:
    if not frame_id:
        raise FigmaSceneEmitError("frame_id must be a non-empty Figma node id")
    root = document.find_by_id(frame_id)
    if root is None:
        raise FigmaSceneEmitError(f"frame `{frame_id}` not found in document")
    if not isinstance(root, (FrameNode, InstanceNode)):
        raise FigmaSceneEmitError(f"frame `{frame_id}` must be a FRAME or INSTANCE node")
    if root.box is None:
        raise FigmaSceneEmitError(f"frame `{frame_id}` requires an absoluteBoundingBox")
    return root


# ── action transposition (doc model → scene v0 wire) ──────────────────────


def _action_to_wire(action: FigmaAction, conditionals: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """One doc action to its scene v0 wire dict, collecting conditional rules."""
    if isinstance(action, NodeAction):
        navigation = _NAVIGATION_WIRE.get(action.navigation, action.navigation)
        payload: dict[str, Any] = {"type": "node", "navigation": navigation}
        payload["destination_id"] = action.destination_id
        if action.transition_type is not None:
            payload["transition"] = {
                "easing": action.transition_type,
                "duration_ms": float(action.duration) if action.duration is not None else 0.0,
            }
        return payload
    if isinstance(action, SetVariableAction):
        _require_scalar_variable(action)
        return {"type": "set_variable", "variable_id": action.variable_id, "value": action.value}
    if isinstance(action, ConditionalAction):
        if action.conditional_id not in conditionals:
            rule: dict[str, Any] = {"id": action.conditional_id}
            if action.expression_variable_id is not None:
                rule["expression_variable_id"] = action.expression_variable_id
            then_actions = [
                _action_to_wire(branch, conditionals) for branch in action.then_actions
            ]
            if then_actions:
                rule["then_actions"] = then_actions
            else_actions = [
                _action_to_wire(branch, conditionals) for branch in action.else_actions
            ]
            if else_actions:
                rule["else_actions"] = else_actions
            conditionals[action.conditional_id] = rule
        return {"type": "conditional", "conditional_id": action.conditional_id}
    if isinstance(action, UrlAction):
        return {"type": "url", "url": action.url}
    raise FigmaSceneEmitError(
        f"unsupported interaction action type in scene emission: {type(action).__name__}"
    )


def _require_scalar_variable(action: SetVariableAction) -> None:
    """Scene v0 variables are JSON scalars (the RUST-06 ``VariableValue``)."""
    value = action.value
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise FigmaSceneEmitError(
                f"set_variable action `{action.variable_id}` carries a non-finite value"
            )
        return
    raise FigmaSceneEmitError(
        f"set_variable action `{action.variable_id}` carries a non-scalar value "
        f"({type(action.value).__name__}); scene v0 variables are JSON scalars only"
    )


# ── doc-tree helpers ───────────────────────────────────────────────────────


def _containing_instance_map(frame: FigmaNode) -> dict[str, InstanceNode | None]:
    """node id → nearest containing instance (or the node itself)."""
    containing: dict[str, InstanceNode | None] = {}

    def walk(node: FigmaNode, inside: InstanceNode | None) -> None:
        current = node if isinstance(node, InstanceNode) else inside
        containing[node.id] = current
        for child in node.children:
            walk(child, current)

    walk(frame, None)
    return containing


def _expanded_paints(
    frame: FrameNode,
    instance: InstanceNode,
    library: ComponentLibrary,
    assets: Mapping[str, str],
    properties: Mapping[str, str] | None,
) -> list[ScenePaint] | None:
    """Plan one expanded instance variant in frame-local coordinates.

    The expanded subtree is rebased onto the emitted frame's origin (the
    same wrapper trick the codegen twin uses), so the paints carry the
    frame-local positions the prototype's variant groups demand. Note the
    z values here are the fresh plan's local sequence — callers re-base
    groups onto the inline slice's z values from the frame's own walk.
    """
    expanded = library.expand_instance(instance, properties)
    if expanded is None or expanded.box is None:
        return None
    wrapper = FrameNode(
        id=f"{instance.id}:expanded",
        name=instance.name,
        kind=NodeKind.FRAME,
        visible=True,
        children=(expanded,),
        box=replace(frame.box),
    )
    plan = plan_figma_frame(wrapper, assets=assets, component_library=library)
    return list(plan.paints)


# ── prototype emission ──────────────────────────────────────────────────────


def _emit_frame(
    frame: FrameNode,
    library: ComponentLibrary,
    assets: Mapping[str, str],
    conditionals: dict[str, dict[str, Any]],
    change_to_targets: Mapping[str, dict[str, set[str]]],
) -> dict[str, Any]:
    """One prototype frame: baked scene content, hit nodes, and variant groups.

    Variant-managed instances (those with any ``CHANGE_TO`` target from a
    node inside them) paint only through their groups — the default group
    IS the inline walk slice (frame-local, its z values preserved), and
    every other reachable variant re-bases onto the same slice start, so
    the interpreter's composed frame equals the mapped scene at the
    initial selection and interleaves correctly at any other. Everything
    else bakes into the base nodes at the default selection, matching the
    engine's frozen-dump render.
    """
    plan = plan_figma_frame(frame, assets=assets, component_library=library)
    interactive = [
        node for node in frame.walk() if node.interactions and node.box is not None
    ]
    containing = _containing_instance_map(frame)
    managed = {
        instance_id
        for instance_id, targets in change_to_targets.get(frame.id, {}).items()
        if targets
    }
    # Only instances that expand and actually paint in this frame's walk
    # can be managed here; an unresolvable or paintless instance keeps
    # its own base paints (the engine's fall-through behavior).
    slice_by_instance: dict[str, list[ScenePaint]] = {}
    for paint in plan.paints:
        if paint.origin_id in managed and paint.origin_id not in slice_by_instance:
            slice_by_instance[paint.origin_id] = []
        if paint.origin_id in managed:
            slice_by_instance[paint.origin_id].append(paint)
    managed = {instance_id for instance_id in managed if slice_by_instance.get(instance_id)}

    base_nodes: list[dict[str, Any]] = [
        node_to_dict(ClearNode(color_rgba=plan.clear_color))
    ]
    for paint in plan.paints:
        if paint.origin_id in managed:
            continue
        base_nodes.append(node_to_dict(paint.node))

    variants: list[dict[str, Any]] = []
    variant_selections: list[dict[str, str]] = []
    for instance_id in sorted(managed):
        slice_paints = slice_by_instance[instance_id]
        slice_start = int(slice_paints[0].node.z_index)
        instance = containing[instance_id]
        assert instance is not None
        default_variant = library.select_variant(instance, None)
        if default_variant is None:
            raise FigmaSceneEmitError(
                f"instance `{instance_id}` has no resolvable default variant for scene emission"
            )
        targets = {default_variant.component.id} | set(change_to_targets[frame.id][instance_id])
        for variant in sorted(
            (candidate for candidate in library.variants_for(instance)
             if candidate.component.id in targets),
            key=lambda candidate: candidate.component.id,
        ):
            if variant.component.id == default_variant.component.id:
                paints = slice_paints
            else:
                paints = _expanded_paints(
                    frame, instance, library, assets, variant.properties
                )
                if paints is None:
                    raise FigmaSceneEmitError(
                        f"instance `{instance_id}` failed to expand for variant "
                        f"`{variant.component.id}` during scene emission"
                    )
            group_nodes = []
            for offset, paint in enumerate(paints):
                node_payload = node_to_dict(paint.node)
                node_payload["z_index"] = slice_start + offset
                group_nodes.append(node_payload)
            variants.append(
                {
                    "instance_id": instance_id,
                    "variant_id": variant.component.id,
                    "nodes": group_nodes,
                }
            )
        variant_selections.append(
            {"instance_id": instance_id, "variant_id": default_variant.component.id}
        )

    hit_nodes: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for z_index, node in enumerate(interactive):
        hit: dict[str, Any] = {
            "node_id": node.id,
            "x": float(node.box.x),
            "y": float(node.box.y),
            "width": float(node.box.width),
            "height": float(node.box.height),
            "visible": bool(node.visible),
            "z_index": z_index,
        }
        instance = containing.get(node.id)
        if instance is not None:
            hit["instance_id"] = instance.id
        hit_nodes.append(hit)
        for interaction in node.interactions:
            trigger_wire = _TRIGGER_WIRE.get(interaction.trigger.type)
            if trigger_wire is None:
                raise FigmaSceneEmitError(
                    f"unsupported interaction trigger `{interaction.trigger.type}` on node "
                    f"`{node.id}` (the document parser should have dropped it)"
                )
            entry: dict[str, Any] = {"node_id": node.id, "trigger": trigger_wire}
            if interaction.trigger.key_codes:
                entry["key_codes"] = [str(code) for code in interaction.trigger.key_codes]
            actions = [
                _action_to_wire(action, conditionals) for action in interaction.actions
            ]
            if actions:
                entry["actions"] = actions
            entries.append(entry)

    payload: dict[str, Any] = {
        "id": frame.id,
        "name": str(frame.name),
        "x": float(frame.box.x),
        "y": float(frame.box.y),
        "width": float(frame.box.width),
        "height": float(frame.box.height),
        "base_nodes": base_nodes,
    }
    if hit_nodes:
        payload["hit_nodes"] = hit_nodes
    if variants:
        payload["variants"] = variants
    return {
        "frame": payload,
        "entries": entries,
        "variant_selections": variant_selections,
    }


def _collect_change_to_targets(
    frames: list[FrameNode],
) -> dict[str, dict[str, set[str]]]:
    """frame id → instance id → change_to destination component ids.

    The full engine scope: every trigger (hover, click, press, drag, key,
    timeout), including destinations nested inside conditional branches —
    the D7 flip table is a strict subset of this set. Nodes without an
    absoluteBoundingBox never reach the emitted hit nodes (the engine's
    hit-test cannot consider them), so their actions stay out too.
    """

    def targets_in(actions: tuple[FigmaAction, ...]) -> set[str]:
        found: set[str] = set()
        for action in actions:
            if isinstance(action, NodeAction) and action.navigation == "CHANGE_TO":
                if action.destination_id:
                    found.add(action.destination_id)
            elif isinstance(action, ConditionalAction):
                found |= targets_in(action.then_actions)
                found |= targets_in(action.else_actions)
        return found

    result: dict[str, dict[str, set[str]]] = {}
    for frame in frames:
        containing = _containing_instance_map(frame)
        per_instance: dict[str, set[str]] = {}
        for node in frame.walk():
            if not node.interactions or node.box is None:
                continue
            instance = containing.get(node.id)
            if instance is None:
                continue
            for interaction in node.interactions:
                targets = targets_in(interaction.actions)
                if targets:
                    per_instance.setdefault(instance.id, set()).update(targets)
        if per_instance:
            result[frame.id] = per_instance
    return result


def _canvas_frames(document: FigmaDocument) -> tuple[CanvasNode, list[FrameNode]]:
    canvases = document.canvases()
    if not canvases:
        raise FigmaSceneEmitError("document contains no canvas to emit as a prototype")
    frames: list[FrameNode] = []
    for canvas in canvases:
        frames.extend(canvas.child_frames())
    if not frames:
        raise FigmaSceneEmitError("document contains no screen frames to emit as a prototype")
    for canvas in canvases:
        if canvas.prototype_start_node_id:
            return canvas, frames
    return canvases[0], frames


def _emit_prototype(
    document: FigmaDocument,
    library: ComponentLibrary,
    assets: Mapping[str, str],
) -> str:
    start_canvas, frames = _canvas_frames(document)
    start_frame_id = start_canvas.prototype_start_node_id or frames[0].id
    if not any(frame.id == start_frame_id for frame in frames):
        raise FigmaSceneEmitError(
            f"prototype start frame `{start_frame_id}` is not a canvas child frame"
        )

    change_to_targets = _collect_change_to_targets(frames)
    conditionals: dict[str, dict[str, Any]] = {}
    frame_payloads: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    variant_selections: list[dict[str, str]] = []
    for frame in frames:
        emitted = _emit_frame(frame, library, assets, conditionals, change_to_targets)
        frame_payloads.append(emitted["frame"])
        entries.extend(emitted["entries"])
        variant_selections.extend(emitted["variant_selections"])

    prototype: dict[str, Any] = {
        "version": SCENE_FORMAT_VERSION,
        "start_frame_id": start_frame_id,
        "frames": frame_payloads,
    }
    if entries:
        prototype["entries"] = entries
    if conditionals:
        prototype["conditionals"] = [conditionals[key] for key in sorted(conditionals)]
    if variant_selections:
        prototype["variant_selections"] = variant_selections
    return json.dumps(prototype, indent=2, ensure_ascii=False, allow_nan=False)


# ── asset manifest ─────────────────────────────────────────────────────────


def _emit_assets(
    frames: list[FrameNode],
    library: ComponentLibrary,
    assets: Mapping[str, str],
    manifest_assets: Mapping[str, str],
    bake_assets: Mapping[str, str],
) -> str:
    referenced: dict[str, list[str]] = {}
    for frame in frames:
        plan = plan_figma_frame(frame, assets=assets, component_library=library)
        for paint in plan.paints:
            if not isinstance(paint.node, ImageNode):
                continue
            node_id = paint.source.id.removesuffix(":expanded")
            referenced.setdefault(paint.node.image_id, [])
            if node_id not in referenced[paint.node.image_id]:
                referenced[paint.node.image_id].append(node_id)

    manifest_ids = set(manifest_assets.values())
    bake_ids = set(bake_assets.values())
    entries = []
    for asset_id in sorted(referenced):
        if asset_id in manifest_ids:
            source = "manifest"
        elif asset_id in bake_ids:
            source = "baked"
        else:
            raise FigmaSceneEmitError(
                f"image draw references unknown asset id `{asset_id}` during scene emission"
            )
        entries.append(
            {
                "asset_id": asset_id,
                "node_ids": sorted(referenced[asset_id]),
                "source": source,
            }
        )
    payload = {
        "version": SCENE_FORMAT_VERSION,
        "note": (
            "ids only — payload bytes live in the consumer's asset table "
            "(id -> hash -> bytes; hashes compute at load), never inlined"
        ),
        "assets": entries,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False)


# ── public API ─────────────────────────────────────────────────────────────


def compile_figma_scene(
    document: FigmaDocument,
    *,
    frame_id: str,
    assets: Mapping[str, str] | None = None,
) -> FigmaSceneBundle:
    """Compile the scene bundle (scene + prototype + asset manifest) for one frame.

    The same doc-model walk and fallback bake list the NATIVE-03 codegen
    uses (``compute_bake_assets`` enrichment included), emitted in the
    runtime-facing scene format. Deterministic: the same document in,
    byte-identical texts out.
    """
    root = _require_root(document, frame_id)
    library = build_component_library(document)
    manifest_assets = dict(assets or {})
    # The NATIVE-04 fallback bake list covers every emitted frame, not just
    # the compiled one: the prototype plans every canvas child frame, so a
    # secondary frame's unmanifested vector must bake into a referenced
    # image draw exactly like the primary's (Bugbot pass 2 — otherwise the
    # vector warn+skips in the emitted prototype with no diagnostic).
    # Frames bake in canvas order, accumulating: a vector already baked
    # for an earlier frame never re-bakes.
    _start_canvas, frames = _canvas_frames(document)
    bake_assets: dict[str, str] = {}
    for frame in frames:
        bake_assets.update(
            compute_bake_assets(
                document,
                frame_id=frame.id,
                assets={**manifest_assets, **bake_assets},
            )
        )
    effective_assets = {**manifest_assets, **bake_assets}

    mapping = map_figma_frame_to_scene(
        root, assets=effective_assets, component_library=library
    )
    scene_text = dumps_document(mapping.frame)
    prototype_text = _emit_prototype(document, library, effective_assets)
    assets_text = _emit_assets(
        frames, library, effective_assets, manifest_assets, bake_assets
    )
    return FigmaSceneBundle(
        scene_text=scene_text,
        prototype_text=prototype_text,
        assets_text=assets_text,
        scene_frame=mapping.frame,
        stats={
            field: getattr(mapping.stats, field)
            for field in mapping.stats.__dataclass_fields__
        },
        warnings=tuple(mapping.warnings),
    )