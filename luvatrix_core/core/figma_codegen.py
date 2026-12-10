"""Native Luvatrix app codegen backend for the Figma doc model (NATIVE-03).

Compiles the #400 typed document into a native Luvatrix app: an
``app.toml`` manifest plus a generated component tree under
``generated/`` that a hand-written ``app_main.py`` seam drives through
the core SceneFrame paint surface (the NATIVE-01 targets: ``image`` /
``shadow`` / extended ``text``). The emitter walks the doc model through
the shared visit-order contract (:func:`figma_scene.plan_figma_frame`)
and emits the identical draw calls as Python source with literal
parameters — the runtime mapping replays the same stream through
``draw_figma_scene``, so behavioral parity is structural, not
re-derived.

Compilation contract (plans/figma-native-compiler):

- **Layout is baked-absolute** from the REST-resolved
  ``absoluteBoundingBox`` values (decision D5); Figma constraints are
  treated as absolute (D8).
- **Variants** (#408) compile to literal component selections: one
  builder per referenced variant, plus a dispatch per flip-capable
  instance. **Interactions** compile to a D7-scoped flip table —
  hover/click ``CHANGE_TO`` actions only — in
  ``generated/interactions.py``; the equivalent #412
  ``InteractionEngine`` construction stays a hand-written seam because
  the emitted app carries no runtime doc-model dependency.
- **Binding** (#409) compiles to repeat-region seam data in
  ``generated/bindings.py`` (region ids, pitch, template, field names)
  that hand code pairs with runtime records in the documented shape.
- **Assets** (#411 icon manifest) compile to references in
  ``generated/assets.py`` — node id to asset id — never inlined
  payloads; image draws stay geometry-only until a payload loader is
  wired (targets skip them, per the NATIVE-01 contract). Fonts may be
  embedded in the app at runtime but never emitted or vendored (D3).
- **Fallback bake list (NATIVE-04)**: every vector the shared mapping
  would warn+skip and the manifest does not already carry gets a
  deterministic baked asset id (``assets/baked/<slug>.svg``, SVG-first
  per the #411 conventions) via :func:`compute_bake_assets`, a codegen
  warning naming the assignment, and an image draw in the emitted tree
  through the merged ``ASSET_FOR`` lookup. Hidden subtrees never bake.
  Blur effects are a documented gap: the doc parser drops them at parse
  time, so they are invisible to both the mapping and this emitter.
- **Regeneration safety**: same doc in, byte-identical ``generated/``
  out (sorted emission, no timestamps, no hash-order iteration); the
  writer only ever writes ``app.toml`` and ``generated/**`` — the output
  allowlist — so hand files survive regeneration untouched.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from .figma_binding import find_repeat_templates
from .figma_components import ComponentLibrary, build_component_library
from .figma_document import (
    FigmaDocument,
    FigmaNode,
    FrameNode,
    InstanceNode,
    NodeAction,
    NodeKind,
    TextNode as FigmaDocumentTextNode,
)
from .figma_scene import (
    FigmaSceneStats,
    RgbBytes,
    ScenePaint,
    plan_figma_frame,
)
from .scene_graph import (
    CircleNode,
    ImageNode,
    RectNode,
    RoundedRectNode,
    ShadowNode,
    TextNode as SceneTextNode,
)

__all__ = [
    "FigmaCodegenError",
    "GeneratedApp",
    "compile_figma_app",
    "compute_bake_assets",
    "write_generated_app",
]

_D7_TRIGGERS = ("ON_HOVER", "ON_CLICK")
_GENERATED_PACKAGE = "generated"
_BAKE_ASSET_DIR = "assets/baked"


class FigmaCodegenError(ValueError):
    """Raised when the codegen cannot compile or refuses to write output."""


@dataclass(frozen=True)
class GeneratedApp:
    """Deterministic compile output: sorted (relative posix path, text) files.

    ``digest`` is the regeneration hash golden (sha256 over the sorted
    path+text set); ``stats`` and ``warnings`` mirror the scene-mapping
    plan for the compiled frame (plus codegen-specific skip warnings) so
    parity tooling can compare codegen output against the runtime walk.
    """

    app_id: str
    frame_id: str
    files: tuple[tuple[str, str], ...]
    stats: FigmaSceneStats
    warnings: tuple[str, ...]
    logical_size: tuple[int, int]

    @property
    def digest(self) -> str:
        payload = "\0".join(f"{path}\0{text}" for path, text in self.files)
        return "SHA256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass
class _ComponentUnit:
    """One collapsed-instance component builder and its variant plans."""

    instance: InstanceNode
    builder_name: str
    default_key: str
    variant_plans: list[tuple[str, list[ScenePaint]]]

    @property
    def dispatch(self) -> bool:
        return len(self.variant_plans) > 1 or bool(self.default_key)


# ── input validation and output allowlist ───────────────────────────────────


def _require_root(document: FigmaDocument, frame_id: str) -> FrameNode | InstanceNode:
    if not frame_id:
        raise FigmaCodegenError("frame_id must be a non-empty Figma node id")
    root = document.find_by_id(frame_id)
    if root is None:
        raise FigmaCodegenError(f"frame `{frame_id}` not found in document")
    if not isinstance(root, (FrameNode, InstanceNode)):
        raise FigmaCodegenError(f"frame `{frame_id}` must be a FRAME or INSTANCE node")
    if root.box is None:
        raise FigmaCodegenError(f"frame `{frame_id}` requires an absoluteBoundingBox")
    return root


def _check_allowlisted(relpath: str) -> None:
    path = PurePosixPath(relpath)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise FigmaCodegenError(f"codegen output path outside the allowlist: {relpath!r}")
    if str(path) == "app.toml":
        return
    if path.parts[0] == _GENERATED_PACKAGE and len(path.parts) > 1:
        return
    raise FigmaCodegenError(f"codegen output path outside the allowlist: {relpath!r}")


def write_generated_app(generated: GeneratedApp, output_root: str | Path) -> tuple[Path, ...]:
    """Write a compiled app into ``output_root`` under the output allowlist.

    Only ``app.toml`` and ``generated/**`` may be written; hand files are
    never touched. Stale files under ``generated/`` (from earlier
    regenerations) are pruned so the on-disk tree stays byte-identical
    to the compile output.
    """
    root_path = Path(output_root)
    for relpath, _text in generated.files:
        _check_allowlisted(relpath)
    written: list[Path] = []
    for relpath, text in sorted(generated.files):
        target = root_path / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(target)
    emitted = {relpath for relpath, _text in generated.files}
    package_dir = root_path / _GENERATED_PACKAGE
    if package_dir.is_dir():
        for existing in sorted(package_dir.rglob("*")):
            if existing.is_file() and existing.relative_to(root_path).as_posix() not in emitted:
                existing.unlink()
    return tuple(sorted(written))


# ── fallback bake list ───────────────────────────────────────────────────────


def compute_bake_assets(
    document: FigmaDocument,
    *,
    frame_id: str,
    assets: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Baked fallback asset ids for every warn+skip vector of a frame.

    Equals the shared mapping's warn+skip set by construction: probe
    plans (drawn with the manifest assets only) record structural skips,
    and every ``unsupported-vector`` node gets a deterministic SVG-first
    asset id, ``assets/baked/<name-slug>-<id-slug>.svg``, matching the
    #411 export conventions. Vectors that live solely inside non-default
    component variants are covered too: one probe per referenced
    variant of every collapsed instance, deduplicated by node id (the
    same component subtree nodes recur across expansions). Nodes the
    manifest already carries never appear (the probes paint them);
    hidden subtrees never appear (invisible nodes are not part of the
    warn+skip set). The same scheme drives ``tools/figma_export.py`` so
    exported payloads resolve against the emitted references
    byte-for-byte.
    """
    root = _require_root(document, frame_id)
    library = build_component_library(document)
    manifest_assets = dict(assets or {})
    bake: dict[str, str] = {}

    def record_vector_skips(plan: Any) -> None:
        for skip in plan.skipped:
            if skip.reason != "unsupported-vector":
                continue
            node_id = skip.node_id.removesuffix(":expanded")
            if node_id not in bake:
                bake[node_id] = f"{_BAKE_ASSET_DIR}/{_slug(skip.name)}-{_slug(node_id)}.svg"

    record_vector_skips(plan_figma_frame(root, assets=manifest_assets, component_library=library))
    for node in root.walk():
        if not isinstance(node, InstanceNode) or node.children:
            continue
        if library.component_set_for(node) is None:
            continue
        for variant in library.variants_for(node):
            record_vector_skips(
                plan_figma_frame(
                    root,
                    assets=manifest_assets,
                    component_library=library,
                    variant_overrides={node.id: variant.properties},
                )
            )
    return dict(sorted(bake.items()))


# ── deterministic formatting helpers ───────────────────────────────────────


def _slug(value: str) -> str:
    parts = []
    for char in value:
        parts.append(char.lower() if char.isalnum() else "_")
    slug = "".join(parts)
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug.strip("_") or "node"


def _fmt_float(value: float | None) -> str:
    if value is None:
        return "None"
    return repr(float(value))


def _color_name(color: tuple[int, int, int, int]) -> str:
    r, g, b, a = (int(channel) for channel in color)
    if a >= 255:
        return f"COLOR_{r:02X}{g:02X}{b:02X}"
    return f"COLOR_{r:02X}{g:02X}{b:02X}{a:02X}"


def _anchor_comment(source: FigmaNode) -> str:
    node_id = source.id.removesuffix(":expanded")
    name = " ".join(str(source.name).split())
    if name:
        return f"# figma `{node_id}` ({name})"
    return f"# figma `{node_id}`"


def _variant_key(properties: Mapping[str, str]) -> str:
    return ", ".join(f"{key}={value}" for key, value in sorted(properties.items()))


def _font_key(node: SceneTextNode) -> tuple[str, int, float, float | None, float]:
    return (
        node.font_family,
        int(node.font_weight),
        float(node.font_size_px),
        node.line_height_px,
        float(node.letter_spacing_px),
    )


def _font_constant_name(key: tuple[str, int, float, float | None, float]) -> str:
    family, weight, size, _line_height, _letter_spacing = key
    return f"FONT_{_slug(family).upper()}_{weight}_{int(round(size))}"


# ── token table ─────────────────────────────────────────────────────────────


class _TokenTable:
    """Deduplicated color and typography constants, deterministically named."""

    def __init__(self) -> None:
        self.colors: dict[tuple[int, int, int, int], str] = {}
        self.fonts: dict[tuple[str, int, float, float | None, float], str] = {}

    def color(self, color: tuple[int, int, int, int]) -> str:
        if color not in self.colors:
            self.colors[color] = _color_name(color)
        return self.colors[color]

    def font(self, node: SceneTextNode) -> str:
        key = _font_key(node)
        if key not in self.fonts:
            base = _font_constant_name(key)
            name = base
            index = 2
            while name in self.fonts.values():
                name = f"{base}_{index}"
                index += 1
            self.fonts[key] = name
        return self.fonts[key]

    def register(self, node: Any) -> None:
        if isinstance(node, RectNode | RoundedRectNode):
            self.color(node.color_rgba)
        elif isinstance(node, CircleNode):
            self.color(node.fill_rgba)
            self.color(node.stroke_rgba)
        elif isinstance(node, SceneTextNode):
            self.color(node.color_rgba)
            self.font(node)
        elif isinstance(node, ShadowNode):
            self.color(node.color_rgba)
        elif isinstance(node, ImageNode):
            pass
        else:
            raise FigmaCodegenError(
                f"unsupported scene node type in codegen emission: {type(node).__name__}"
            )

    def render(self, clear_color: RgbBytes) -> str:
        lines = [
            '"""Generated paint tokens (compiler output — regenerate, do not edit).',
            "",
            "Deduplicated color and typography constants referenced by the",
            "generated builders. Hand code may remap these for theming seams;",
            "geometry stays baked-absolute in the builders (decision D5).",
            '"""',
            "",
            f"CLEAR_COLOR = {clear_color!r}",
            "",
        ]
        for color in sorted(self.colors, key=lambda value: self.colors[value]):
            lines.append(f"{self.colors[color]} = {color!r}")
        lines.append("")
        lines.append("# family, weight, size, line_height_px, letter_spacing_px")
        for key in sorted(self.fonts, key=lambda value: self.fonts[value]):
            lines.append(f"{self.fonts[key]} = {key!r}")
        lines.append("")
        return "\n".join(lines)


# ── paint emitters ──────────────────────────────────────────────────────────


def _emit_paint(paint: ScenePaint, tokens: _TokenTable, indent: str = "    ") -> list[str]:
    """Emit one anchored scene paint as a literal SceneFrame call."""
    node = paint.node
    if isinstance(node, RectNode):
        return [
            f"{indent}frame.rect(",
            f"{indent}    x={_fmt_float(node.x)},",
            f"{indent}    y={_fmt_float(node.y)},",
            f"{indent}    width={_fmt_float(node.width)},",
            f"{indent}    height={_fmt_float(node.height)},",
            f"{indent}    color=tokens.{tokens.color(node.color_rgba)},",
            f"{indent})",
        ]
    if isinstance(node, RoundedRectNode):
        # The core SceneFrame rounded_rect target carries no stroke
        # parameters (the web shim does); emission follows the core
        # surface and draw_figma_scene's capability detection, so stroke
        # fields stay in the mapping until the paint surface grows them.
        return [
            f"{indent}frame.rounded_rect(",
            f"{indent}    x={_fmt_float(node.x)},",
            f"{indent}    y={_fmt_float(node.y)},",
            f"{indent}    width={_fmt_float(node.width)},",
            f"{indent}    height={_fmt_float(node.height)},",
            f"{indent}    radius={_fmt_float(node.radius)},",
            f"{indent}    color=tokens.{tokens.color(node.color_rgba)},",
            f"{indent})",
        ]
    if isinstance(node, CircleNode):
        return [
            f"{indent}frame.circle(",
            f"{indent}    cx={_fmt_float(node.cx)},",
            f"{indent}    cy={_fmt_float(node.cy)},",
            f"{indent}    radius={_fmt_float(node.radius)},",
            f"{indent}    fill=tokens.{tokens.color(node.fill_rgba)},",
            f"{indent}    stroke=tokens.{tokens.color(node.stroke_rgba)},",
            f"{indent}    stroke_width={_fmt_float(node.stroke_width)},",
            f"{indent})",
        ]
    if isinstance(node, SceneTextNode):
        return [
            f"{indent}family, weight, size, line_height_px, letter_spacing_px = tokens.{tokens.font(node)}",
            f"{indent}frame.text(",
            f"{indent}    {node.text!r},",
            f"{indent}    x={_fmt_float(node.x)},",
            f"{indent}    y={_fmt_float(node.y)},",
            f"{indent}    font_size_px=size,",
            f"{indent}    color=tokens.{tokens.color(node.color_rgba)},",
            f"{indent}    max_width_px={_fmt_float(node.max_width_px)},",
            f"{indent}    line_height_px=line_height_px,",
            f"{indent}    letter_spacing_px=letter_spacing_px,",
            f"{indent}    font_weight=weight,",
            f"{indent}    align_horizontal={node.align_horizontal!r},",
            f"{indent}    align_vertical={node.align_vertical!r},",
            f"{indent}    box_width_px={_fmt_float(node.box_width_px)},",
            f"{indent}    box_height_px={_fmt_float(node.box_height_px)},",
            f"{indent}    font_family=family,",
            f"{indent})",
        ]
    if isinstance(node, ImageNode):
        return [
            f"{indent}frame.image(",
            f"{indent}    assets.ASSET_FOR[{paint.source.id.removesuffix(':expanded')!r}],",
            f"{indent}    x={_fmt_float(node.x)},",
            f"{indent}    y={_fmt_float(node.y)},",
            f"{indent}    width={_fmt_float(node.width)},",
            f"{indent}    height={_fmt_float(node.height)},",
            f"{indent}    opacity=1.0,",
            f"{indent})",
        ]
    if isinstance(node, ShadowNode):
        return [
            f"{indent}frame.shadow(",
            f"{indent}    {_fmt_float(node.x)},",
            f"{indent}    {_fmt_float(node.y)},",
            f"{indent}    {_fmt_float(node.width)},",
            f"{indent}    {_fmt_float(node.height)},",
            f"{indent}    {_fmt_float(node.radius)},",
            f"{indent}    tokens.{tokens.color(node.color_rgba)},",
            f"{indent}    offset_x={_fmt_float(node.offset_x)},",
            f"{indent}    offset_y={_fmt_float(node.offset_y)},",
            f"{indent}    blur_radius={_fmt_float(node.blur_radius)},",
            f"{indent}    spread={_fmt_float(node.spread)},",
            f"{indent})",
        ]
    raise FigmaCodegenError(f"unsupported scene node type in codegen emission: {type(node).__name__}")


def _emit_paint_group(paints: list[ScenePaint], tokens: _TokenTable) -> list[str]:
    """Emit anchored paint calls grouped per source node."""
    lines: list[str] = []
    last_anchor: str | None = None
    for paint in paints:
        anchor = _anchor_comment(paint.source)
        if anchor != last_anchor:
            lines.append(f"    {anchor}")
            last_anchor = anchor
        lines.extend(_emit_paint(paint, tokens))
        lines.append("")
    return lines


# ── compilation internals ───────────────────────────────────────────────────


def _containing_instance_map(root: FigmaNode) -> dict[str, InstanceNode | None]:
    """Map every node id under root to its containing instance (or None)."""
    containing: dict[str, InstanceNode | None] = {}

    def walk(node: FigmaNode, inside: InstanceNode | None) -> None:
        current = node if isinstance(node, InstanceNode) else inside
        containing[node.id] = current
        for child in node.children:
            walk(child, current)

    walk(root, None)
    return containing


def _match_flip_action(
    node: FigmaNode,
    instance: InstanceNode,
    action: NodeAction,
    library: ComponentLibrary,
) -> tuple[str, str | None]:
    """Resolve one CHANGE_TO action to (variant key, warning).

    Returns ``("", warning)`` when the target is not a variant of the
    instance's component set (mirroring the runtime engine's
    ``CHANGE_TO_WITHOUT_INSTANCE`` no-op) and ``("", None)`` when the
    action is out of D7 scope.
    """
    if action.navigation != "CHANGE_TO":
        return "", None
    target_id = action.destination_id or ""
    match = next(
        (variant for variant in library.variants_for(instance) if variant.component.id == target_id),
        None,
    )
    if match is None:
        return "", (
            f"codegen: CHANGE_TO target `{target_id}` on node `{node.id}` is not a "
            f"variant of instance `{instance.id}`'s component set; flip skipped"
        )
    return _variant_key(match.properties), None


def _record_flip(
    flips: dict[str, dict[str, str]],
    instance_id: str,
    trigger_type: str,
    key: str,
) -> str | None:
    """Record one D7 flip; multiple CHANGE_TO actions take last write."""
    table = flips.setdefault(instance_id, {})
    previous = table.get(trigger_type)
    table[trigger_type] = key
    if previous is not None and previous != key:
        return (
            f"codegen: multiple CHANGE_TO actions on `{trigger_type}` for instance "
            f"`{instance_id}`; last write wins (`{key}`)"
        )
    return None


def _collect_flip_targets(
    root: FigmaNode,
    library: ComponentLibrary,
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Compile the D7 flip table: instance id -> trigger -> variant key.

    Only hover/click ``CHANGE_TO`` actions apply (decision D7); other
    triggers and action kinds stay out.
    """
    flips: dict[str, dict[str, str]] = {}
    warnings: list[str] = []
    containing = _containing_instance_map(root)
    for node in root.walk():
        instance = containing.get(node.id)
        if instance is None:
            continue
        for interaction in node.interactions:
            if interaction.trigger.type not in _D7_TRIGGERS:
                continue
            for action in interaction.actions:
                if not isinstance(action, NodeAction):
                    continue
                key, warning = _match_flip_action(node, instance, action, library)
                if warning is not None:
                    warnings.append(warning)
                elif key:
                    write_warning = _record_flip(flips, instance.id, interaction.trigger.type, key)
                    if write_warning is not None:
                        warnings.append(write_warning)
    return flips, warnings


def _plan_expanded_instance(
    root: FrameNode | InstanceNode,
    instance: InstanceNode,
    properties: Mapping[str, str] | None,
    assets: Mapping[str, str],
    library: ComponentLibrary,
) -> tuple[str, list[ScenePaint]]:
    """Plan one expanded instance variant in root coordinates.

    The expanded synthetic frame is rebased onto the mapping root's origin
    and wrapped under a paintless parent frame, so the plan visits the
    expanded node itself (its own fills, shadows, radii) exactly like the
    base-plan slice does, with identical coordinates.
    """
    assert root.box is not None
    expanded = library.expand_instance(instance, properties)
    if expanded is None or expanded.box is None:
        raise FigmaCodegenError(f"instance `{instance.id}` failed to expand for codegen")
    wrapper = FrameNode(
        id=f"{instance.id}:codegen",
        name=instance.name,
        kind=NodeKind.FRAME,
        visible=True,
        children=(expanded,),
        box=replace(root.box),
    )
    plan = plan_figma_frame(wrapper, assets=assets, component_library=library)
    variant = library.select_variant(instance, properties)
    key = _variant_key(variant.properties) if variant is not None else ""
    return key, list(plan.paints)


def _build_flip_unit(
    root: FrameNode | InstanceNode,
    node: InstanceNode,
    library: ComponentLibrary,
    assets: Mapping[str, str],
    instance_flips: dict[str, str],
    builder: str,
) -> _ComponentUnit:
    """A flip-capable unit: default plan plus one plan per D7 target variant."""
    wanted = set(instance_flips.values())
    default_key, default_plan = _plan_expanded_instance(root, node, None, assets, library)
    plans: list[tuple[str, list[ScenePaint]]] = [(default_key, default_plan)]
    for variant in sorted(library.variants_for(node), key=lambda item: _variant_key(item.properties)):
        key = _variant_key(variant.properties)
        if key == default_key or key not in wanted:
            continue
        plans.append(_plan_expanded_instance(root, node, variant.properties, assets, library))
    variant_keys = {key for key, _ in plans}
    for trigger_key in sorted(instance_flips.values()):
        if trigger_key not in variant_keys:
            raise FigmaCodegenError(
                f"instance `{node.id}` references variant `{trigger_key}` that failed to compile"
            )
    return _ComponentUnit(instance=node, builder_name=builder, default_key=default_key, variant_plans=plans)


def _build_units(
    root: FrameNode | InstanceNode,
    library: ComponentLibrary,
    assets: Mapping[str, str],
    flips: dict[str, dict[str, str]],
) -> list[_ComponentUnit]:
    """Component units for every childless expandable instance, in visit order."""
    units: list[_ComponentUnit] = []
    for node in root.walk():
        if not isinstance(node, InstanceNode) or node.children:
            continue
        if library.component_set_for(node) is None or library.expand_instance(node) is None:
            continue
        builder = f"build_{_slug(node.name)}__{_slug(node.id)}"
        if node.id in flips:
            units.append(_build_flip_unit(root, node, library, assets, flips[node.id], builder))
        else:
            key, paints = _plan_expanded_instance(root, node, None, assets, library)
            units.append(
                _ComponentUnit(instance=node, builder_name=builder, default_key="", variant_plans=[(key, paints)])
            )
    return units


def _segment_plan(plan_paints: list[ScenePaint], units: list[_ComponentUnit]) -> list[tuple[str, Any]]:
    """Split the base plan into inline paint groups and component calls."""
    unit_by_origin = {unit.instance.id: unit for unit in units}
    segments: list[tuple[str, Any]] = []
    for paint in plan_paints:
        unit = unit_by_origin.get(paint.origin_id) if paint.origin_id else None
        if unit is not None:
            if segments and segments[-1][0] == "call" and segments[-1][1] is unit:
                continue
            segments.append(("call", unit))
        elif segments and segments[-1][0] == "inline":
            segments[-1][1].append(paint)
        else:
            segments.append(("inline", [paint]))
    return segments


# ── module renderers ────────────────────────────────────────────────────────


def _render_screens(
    frame_id: str,
    frame_name: str,
    logical_size: tuple[int, int],
    segments: list[tuple[str, Any]],
    tokens: _TokenTable,
) -> str:
    uses_assets = any(
        isinstance(paint.node, ImageNode)
        for kind, payload in segments
        if kind == "inline"
        for paint in payload
    )
    import_line = "from . import assets, components, tokens" if uses_assets else "from . import components, tokens"
    lines = [
        '"""Generated screen builders (compiler output — regenerate, do not edit).',
        "",
        "Paints the compiled Figma frame through the core SceneFrame surface",
        "in the shared visit order (`figma_scene.plan_figma_frame`); component",
        "subtrees live in `components` and every paint carries a node-id anchor.",
        "`variant_choices` is the D7 interaction seam: hand code passes",
        "instance-id -> variant-key selections gathered from",
        "`interactions.VARIANT_FLIPS`.",
        '"""',
        "",
        import_line,
        "",
        f"LOGICAL_SIZE = {logical_size!r}",
        "CLEAR_COLOR = tokens.CLEAR_COLOR",
        "",
        "",
        "def build_screen(frame, *, variant_choices=None):",
        f'    """Screen for Figma frame `{frame_id}` ({" ".join(frame_name.split())})."""',
        "    if variant_choices is None:",
        "        variant_choices = {}",
        "",
    ]
    for kind, payload in segments:
        if kind == "inline":
            lines.extend(_emit_paint_group(payload, tokens))
        else:
            unit: _ComponentUnit = payload
            lines.append(f"    {_anchor_comment(unit.instance)}")
            if unit.dispatch:
                lines.append(
                    f"    components.{unit.builder_name}(frame, variant_choices.get({unit.instance.id!r}))"
                )
            else:
                lines.append(f"    components.{unit.builder_name}(frame)")
            lines.append("")
    lines.extend(
        [
            "",
            "",
            f"SCREENS = {{{frame_id!r}: build_screen}}",
            f'SCREEN_NODE_IDS = {{"build_screen": {frame_id!r}}}',
            "",
        ]
    )
    return "\n".join(lines)


def _builder_node_id_map(units: list[_ComponentUnit]) -> dict[str, str]:
    """Builder name -> Figma instance id anchors, in unit order."""
    builder_node_ids: dict[str, str] = {}
    for unit in units:
        builder_node_ids[unit.builder_name] = unit.instance.id
        if unit.dispatch:
            for key, _paints in unit.variant_plans:
                builder_node_ids[f"{unit.builder_name}__{_slug(key)}"] = unit.instance.id
    return builder_node_ids


def _render_components(units: list[_ComponentUnit], tokens: _TokenTable) -> str:
    builder_node_ids = _builder_node_id_map(units)
    uses_assets = any(
        isinstance(paint.node, ImageNode)
        for unit in units
        for _key, paints in unit.variant_plans
        for paint in paints
    )
    lines = [
        '"""Generated component builders (compiler output — regenerate, do not edit).',
        "",
        "One builder per collapsed Figma instance, keyed to its node id",
        "(`BUILDER_NODE_IDS`); flip-capable instances carry one builder per",
        "referenced variant (#408 literal selections) plus a dispatch driven by",
        "the D7 flip seam. Coordinates are baked-absolute (decision D5).",
        '"""',
        "",
        f"from . import {'assets, ' if uses_assets else ''}tokens",
        "",
        "BUILDER_NODE_IDS = {",
    ]
    for name, node_id in builder_node_ids.items():
        lines.append(f"    {name!r}: {node_id!r},")
    lines.extend(["}", "", ""])

    for unit in units:
        lines.extend(_render_component_unit(unit, tokens))

    lines.extend(["", "VARIANT_BUILDERS = {"])
    for unit in units:
        if not unit.dispatch:
            continue
        lines.append(f"    {unit.instance.id!r}: {{")
        for key, _paints in unit.variant_plans:
            lines.append(f"        {key!r}: {unit.builder_name}__{_slug(key)},")
        lines.append("    },")
    lines.extend(["}", ""])
    return "\n".join(lines)


def _render_component_unit(unit: _ComponentUnit, tokens: _TokenTable) -> list[str]:
    """Render one unit's dispatch and variant builders."""
    instance = unit.instance
    name = " ".join(str(instance.name).split())
    lines: list[str] = []
    if not unit.dispatch:
        lines.append(f"def {unit.builder_name}(frame):")
        lines.append(f'    """Component builder for Figma instance `{instance.id}` ({name})."""')
        lines.append("")
        for _key, paints in unit.variant_plans:
            lines.extend(_emit_paint_group(paints, tokens))
        lines.append("")
        return lines
    lines.append(f"def {unit.builder_name}(frame, variant=None):")
    lines.append(
        f'    """Variant dispatch for Figma instance `{instance.id}` ({name}) — D7 hover/click flips."""'
    )
    lines.append("    if variant is None:")
    lines.append(f"        variant = {unit.default_key!r}")
    lines.append(f"    builder = VARIANT_BUILDERS[{instance.id!r}].get(variant)")
    lines.append("    if builder is None:")
    lines.append(
        f"        raise ValueError('unknown variant ' + repr(variant) + ' for Figma instance {instance.id}')"
    )
    lines.append("    builder(frame)")
    lines.append("")
    for key, paints in unit.variant_plans:
        lines.append(f"def {unit.builder_name}__{_slug(key)}(frame):")
        lines.append(f'    """`{key}` variant of Figma instance `{instance.id}` ({name})."""')
        lines.append("")
        lines.extend(_emit_paint_group(paints, tokens))
        lines.append("")
    return lines


def _render_bindings(root: FrameNode | InstanceNode, library: ComponentLibrary) -> str:
    regions: dict[str, dict[str, Any]] = {}
    for template in find_repeat_templates(root, library):
        expanded = library.expand_instance(template.template_row)
        fields: list[str] = []
        for node in (expanded.walk() if expanded is not None else ()):
            if isinstance(node, FigmaDocumentTextNode) and node.name not in fields:
                fields.append(node.name)
        row = template.template_row
        regions[template.region.id] = {
            "component_set_id": template.component_set.id,
            "template_instance_id": row.id,
            "row_width": float(row.box.width) if row.box else 0.0,
            "row_height": float(row.box.height) if row.box else 0.0,
            "pitch": float(template.pitch),
            "fields": tuple(fields),
        }
    lines = [
        '"""Generated binding seam (compiler output — regenerate, do not edit).',
        "",
        "Repeat-region metadata for the #409 binding conventions: hand code",
        "pairs each region with runtime records in the documented shape —",
        'a record is `{"properties": {...}, "data": {...}}` (or a flat',
        "text mapping); `properties` selects the row variant by subset match",
        "and `data` binds TEXT nodes by node name (see the `fields` tuple).",
        "The compiled rows paint the frozen dump state; rebinding rows with",
        "live records is the hand-written seam (NATIVE-05 wires the demo data).",
        '"""',
        "",
        "REPEAT_REGIONS = {",
    ]
    for region_id in sorted(regions):
        region = regions[region_id]
        lines.append(f"    {region_id!r}: {{")
        for key in sorted(region):
            lines.append(f"        {key!r}: {region[key]!r},")
        lines.append("    },")
    lines.extend(["}", ""])
    return "\n".join(lines)


def _render_interactions(
    root: FrameNode | InstanceNode,
    flips: dict[str, dict[str, str]],
) -> str:
    lines = [
        '"""Generated interaction seam (compiler output — regenerate, do not edit).',
        "",
        "The compiled form of the D7 interaction scope: hover and click",
        "`CHANGE_TO` variant flips only. `VARIANT_FLIPS` maps the Figma",
        "instance id to trigger -> variant key; `FLIP_TARGET_BOXES` carries",
        "each flip target's baked-absolute hit box in frame coordinates so",
        "hand code can hit-test pointer events without the document.",
        "",
        "The equivalent #412 runtime is a hand-written seam: construct",
        "`figma_interactions.InteractionEngine` against the live parsed",
        "document when running with doc access, or wire pointer events to",
        "these tables for the compiled app (NATIVE-05 does the latter for",
        "the demo). Other prototype actions (navigation, variables, URLs)",
        "stay out of v1 native scope.",
        '"""',
        "",
        "VARIANT_FLIPS = {",
    ]
    for instance_id in sorted(flips):
        lines.append(f"    {instance_id!r}: {{")
        for trigger in sorted(flips[instance_id]):
            lines.append(f"        {trigger!r}: {flips[instance_id][trigger]!r},")
        lines.append("    },")
    lines.extend(["}", "", "FLIP_TARGET_BOXES = {"])
    assert root.box is not None
    for instance_id in sorted(flips):
        instance = root.find_by_id(instance_id)
        if isinstance(instance, InstanceNode) and instance.box is not None:
            box = (
                float(instance.box.x) - float(root.box.x),
                float(instance.box.y) - float(root.box.y),
                float(instance.box.width),
                float(instance.box.height),
            )
            lines.append(f"    {instance_id!r}: {box!r},")
    lines.extend(["}", ""])
    return "\n".join(lines)


def _render_assets(manifest_assets: Mapping[str, str], bake_assets: Mapping[str, str]) -> str:
    refs = dict(sorted(manifest_assets.items()))
    bakes = dict(sorted(bake_assets.items()))
    merged = {**refs, **bakes}
    asset_ids = tuple(sorted(set(merged.values())))
    lines = [
        '"""Generated asset references (compiler output — regenerate, do not edit).',
        "",
        "The #411 icon-manifest references: Figma node id -> asset id",
        "(ASSET_REFS) plus the NATIVE-04 baked fallbacks (BAKE_ASSETS):",
        "every vector the paint surface cannot express that the manifest",
        "does not already carry, assigned deterministically by",
        "`compute_bake_assets`. Builders resolve draws through the merged",
        "ASSET_FOR lookup. Image paints stay geometry-only; hand code",
        "resolves asset ids to HxWx4 uint8 rgba payloads at runtime",
        "(targets skip unloaded assets). Payloads are never inlined and",
        "never committed (D3 keeps fonts and binaries out of the repo).",
        '"""',
        "",
        "ASSET_REFS = {",
    ]
    for node_id, asset_id in refs.items():
        lines.append(f"    {node_id!r}: {asset_id!r},")
    lines.extend(["}", "", "BAKE_ASSETS = {"])
    for node_id, asset_id in bakes.items():
        lines.append(f"    {node_id!r}: {asset_id!r},")
    lines.extend(["}", "", "ASSET_FOR = {"])
    for node_id, asset_id in sorted(merged.items()):
        lines.append(f"    {node_id!r}: {asset_id!r},")
    lines.extend(["}", "", f"ASSET_IDS = {asset_ids!r}", ""])
    return "\n".join(lines)


def _render_init(app_id: str, frame_id: str, logical_size: tuple[int, int]) -> str:
    generation = {
        "app_id": app_id,
        "frame_id": frame_id,
        "logical_size": logical_size,
        "generator": "luvatrix_core.core.figma_codegen",
    }
    return "\n".join(
        [
            '"""Generated package root (compiler output — regenerate, do not edit).',
            "",
            "Compiler output for the Figma native codegen backend",
            "(`luvatrix_core.core.figma_codegen`, NATIVE-03). Everything under",
            "generated/ is overwritten on regeneration; hand-written seams live",
            "in the app folder outside this package (app_main.py and siblings).",
            '"""',
            "",
            f"GENERATION = {generation!r}",
            "",
        ]
    )


def _toml_escape(value: str) -> str:
    """Escape a TOML basic string (titles may carry quotes/newlines)."""
    out: list[str] = []
    for char in value:
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        elif char == "\t":
            out.append("\\t")
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return "".join(out)


def _render_app_toml(
    app_id: str,
    root: FrameNode | InstanceNode,
    logical_size: tuple[int, int],
) -> str:
    title = " ".join(str(root.name).split())
    return "\n".join(
        [
            f'app_id = "{app_id}"',
            'protocol_version = "3"',
            'entrypoint = "app_main:create"',
            'required_capabilities = ["window.write"]',
            'optional_capabilities = ["hdi.keyboard", "hdi.mouse", "hdi.trackpad"]',
            "",
            "[display]",
            f"native_width = {logical_size[0]}",
            f"native_height = {logical_size[1]}",
            'default_coordinate_frame = "screen_tl"',
            f'title = "{_toml_escape(title)}"',
            "",
            "[render]",
            'preferred = "scene"',
            'fallbacks = ["scene", "ui", "matrix"]',
            "",
        ]
    )


def _filter_unbuildable_flips(
    flips: dict[str, dict[str, str]],
    units: list[_ComponentUnit],
) -> list[str]:
    """Drop flip entries whose instance never compiled into a builder.

    A dangling entry would point the emitted tables at a builder that
    does not exist; dropping it with a warning keeps the flip table
    closed over the builders that did compile (NATIVE-03 review low).
    """
    built_ids = {unit.instance.id for unit in units}
    dropped: list[str] = []
    for instance_id in sorted(flips):
        if instance_id not in built_ids:
            dropped.append(
                f"codegen: flip table entry for instance `{instance_id}` dropped; "
                f"the instance has no compiled component builder"
            )
            del flips[instance_id]
    return dropped


# ── public API ──────────────────────────────────────────────────────────────


def compile_figma_app(
    document: FigmaDocument,
    *,
    frame_id: str,
    app_id: str,
    assets: Mapping[str, str] | None = None,
    emit_scene: bool = False,
) -> GeneratedApp:
    """Compile one frame of a parsed Figma document into a native app tree.

    ``assets`` is the #411 icon-manifest mapping (Figma node id -> asset
    id); referenced ids compile into ``generated/assets.py`` and
    geometry-only image draws. Vectors the manifest does not carry get
    deterministic baked fallback assignments
    (:func:`compute_bake_assets`) and paint as image draws too, through
    the merged ``ASSET_FOR`` lookup. The output is deterministic: the
    same document in, byte-identical files out.

    ``emit_scene=True`` (RUST-09) adds the scene-format bundle under
    ``generated/`` — ``scene.json``, ``prototype.json``, and
    ``scene-assets.json`` from :mod:`luvatrix_core.core.figma_scene_emit`
    — so the emitted app carries both backends: the generated Python app
    keeps working unchanged through the bridge path while the emitted
    scene runs Python-free on the Rust runtime.
    """
    if not app_id:
        raise FigmaCodegenError("app_id must be a non-empty string")
    root = _require_root(document, frame_id)
    library = build_component_library(document)
    manifest_assets = dict(assets or {})

    # Fallback bake list first (probe plan with manifest assets only),
    # then compile against the enriched set: every warn+skip vector
    # paints as an image draw instead of being skipped.
    bake_assets = compute_bake_assets(document, frame_id=frame_id, assets=manifest_assets)
    effective_assets = {**manifest_assets, **bake_assets}
    codegen_warnings: list[str] = [
        f"codegen: vector `{node_id}` has no manifest asset; baked fallback `{asset_id}` assigned"
        for node_id, asset_id in bake_assets.items()
    ]

    base_plan = plan_figma_frame(root, assets=effective_assets, component_library=library)
    flips, flip_warnings = _collect_flip_targets(root, library)
    codegen_warnings.extend(flip_warnings)
    units = _build_units(root, library, effective_assets, flips)
    codegen_warnings.extend(_filter_unbuildable_flips(flips, units))
    segments = _segment_plan(list(base_plan.paints), units)

    tokens = _TokenTable()
    tokens.color(base_plan.clear_color)
    for kind, payload in segments:
        if kind == "inline":
            for paint in payload:
                tokens.register(paint.node)
    for unit in units:
        for _key, paints in unit.variant_plans:
            for paint in paints:
                tokens.register(paint.node)

    frame_name = " ".join(str(root.name).split())
    files = [
        ("app.toml", _render_app_toml(app_id, root, base_plan.logical_size)),
        ("generated/__init__.py", _render_init(app_id, frame_id, base_plan.logical_size)),
        ("generated/assets.py", _render_assets(manifest_assets, bake_assets)),
        ("generated/bindings.py", _render_bindings(root, library)),
        ("generated/components.py", _render_components(units, tokens)),
        ("generated/interactions.py", _render_interactions(root, flips)),
        (
            "generated/screens.py",
            _render_screens(frame_id, frame_name, base_plan.logical_size, segments, tokens),
        ),
        ("generated/tokens.py", tokens.render(base_plan.clear_color)),
    ]
    if emit_scene:
        from .figma_scene_emit import compile_figma_scene

        bundle = compile_figma_scene(document, frame_id=frame_id, assets=assets)
        files.extend(
            (
                ("generated/scene.json", bundle.scene_text),
                ("generated/prototype.json", bundle.prototype_text),
                ("generated/scene-assets.json", bundle.assets_text),
            )
        )
    return GeneratedApp(
        app_id=app_id,
        frame_id=frame_id,
        files=tuple(sorted(files)),
        stats=base_plan.stats,
        warnings=tuple(base_plan.warnings) + tuple(codegen_warnings),
        logical_size=base_plan.logical_size,
    )