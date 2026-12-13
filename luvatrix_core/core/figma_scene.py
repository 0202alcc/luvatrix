"""Map a parsed Figma document frame onto SceneFrame primitives.

The v1 engine renders the frozen Nomic Assistant web frontend from a
typed Figma document (see ``figma_document``): ``map_figma_frame_to_scene``
walks a frame subtree in paint order and emits typed scene primitives —
solid fills as rect/rounded-rect (with strokes), Switzer typography as
scene text (line height, letter spacing, wrap via ``max_width_px``),
drop-shadow layers as :class:`ShadowNode`, and icon/logo nodes from an
asset manifest as :class:`ImageNode` (no vector re-implementation).
``draw_figma_scene`` replays a mapping onto any SceneFrame-compatible
target, feature-detecting image/shadow/spacing support like the web
shim's ``SceneFrame.image`` convention.

The walk itself lives in :func:`plan_figma_frame` (the shared visit-order
contract): it returns a :class:`FigmaScenePlan` of anchored paints —
each typed scene node paired with the doc-model node that produced it
(``ScenePaint.source``) and the outermost expanded instance owning it
(``ScenePaint.origin_id``, empty for root-level paints). The runtime
mapping consumes the plan to build a :class:`SceneFrame`; the native
codegen backend (``figma_codegen``) consumes the same plan to emit the
identical draw calls as Python source, so visit order is shared by
construction, not re-implemented.

Coordinates are normalized to the mapping root's ``absoluteBoundingBox``
origin; hidden subtrees and unsupported vector shapes are skipped with
warnings and counted in :class:`FigmaSceneStats`. Skip decisions are
also recorded structurally in the plan (``FigmaScenePlan.skipped``,
:class:`SceneSkip`) so downstream consumers — the native codegen's
fallback bake list — can mirror the warn+skip set without parsing
warning strings. ``text_boxes`` carries the mapped text rects so callers
can run numeric parity metrics with a text/non-text split.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Mapping

from .figma_binding import bind_repeat_region
from .figma_document import (
    FigmaNode,
    FrameNode,
    InstanceNode,
    NodeKind,
    PaintedNode,
    SolidPaint,
    TextNode as FigmaDocumentTextNode,
    Typography,
)
from .scene_graph import (
    CircleNode,
    ClearNode,
    ImageNode,
    RectNode,
    RoundedRectNode,
    SceneFrame,
    ShadowNode,
    TextNode as SceneTextNode,
)

__all__ = [
    "FigmaSceneMapping",
    "FigmaScenePlan",
    "FigmaSceneStats",
    "ScenePaint",
    "SceneSkip",
    "draw_figma_scene",
    "map_figma_frame_to_scene",
    "plan_figma_frame",
]


RgbBytes = tuple[int, int, int, int]

_DEFAULT_FONT_FAMILY = "Inter"
_DEFAULT_TEXT_COLOR: RgbBytes = (0, 0, 0, 255)
_VECTOR_ONLY_KINDS = frozenset(
    {
        NodeKind.VECTOR,
        NodeKind.LINE,
        NodeKind.POLYGON,
        NodeKind.STAR,
        NodeKind.BOOLEAN_OPERATION,
    }
)


@dataclass
class FigmaSceneStats:
    rects: int = 0
    rounded_rects: int = 0
    circles: int = 0
    texts: int = 0
    images: int = 0
    shadows: int = 0
    skipped_hidden: int = 0
    skipped_unsupported: int = 0


@dataclass(frozen=True)
class SceneSkip:
    """One mapping warn+skip record: a node the paint surface cannot express.

    Recorded structurally (not parsed back from warning strings) so the
    codegen's fallback bake list can equal the mapping's warn+skip set
    by construction. Reasons: ``unsupported-vector`` (bake-eligible),
    ``missing-box``, ``ellipse-without-fill``.
    """

    node_id: str
    name: str
    kind: str
    reason: str


@dataclass(frozen=True)
class ScenePaint:

    """One typed scene draw with its doc-model anchor.

    ``source`` is the Figma node whose paint produced ``node`` (synthetic
    expanded/row frames carry their derived ids, e.g. ``6492:1:expanded``).
    ``origin_id`` names the outermost collapsed-instance expansion that
    owns the paint — empty when the paint comes from the frame itself —
    so consumers can group paints per component unit. ``kind_key`` is the
    :class:`FigmaSceneStats` bucket the paint counted under.
    """

    source: FigmaNode
    node: Any
    kind_key: str
    origin_id: str = ""


@dataclass(frozen=True)
class FigmaScenePlan:
    clear_color: RgbBytes
    logical_size: tuple[int, int]
    paints: tuple[ScenePaint, ...] = ()
    stats: FigmaSceneStats = field(default_factory=FigmaSceneStats)
    warnings: tuple[str, ...] = ()
    text_boxes: tuple[tuple[float, float, float, float], ...] = ()
    skipped: tuple[SceneSkip, ...] = ()


@dataclass(frozen=True)
class FigmaSceneMapping:
    frame: SceneFrame
    stats: FigmaSceneStats = field(default_factory=FigmaSceneStats)
    warnings: tuple[str, ...] = ()
    text_boxes: tuple[tuple[float, float, float, float], ...] = ()


def _channel_byte(value: float) -> int:
    return max(0, min(255, int(round(float(value) * 255.0))))


def _rgba_bytes(paint: SolidPaint, extra_opacity: float = 1.0) -> RgbBytes:
    alpha = max(0.0, min(1.0, paint.effective_alpha * extra_opacity))
    color = paint.color
    return (
        _channel_byte(color.r),
        _channel_byte(color.g),
        _channel_byte(color.b),
        max(0, min(255, int(round(alpha * 255.0)))),
    )


def _first_visible_paint(paints: tuple[SolidPaint, ...]) -> SolidPaint | None:
    for paint in paints:
        if paint.visible:
            return paint
    return None


def _subtree_size(node: FigmaNode) -> int:
    return 1 + sum(_subtree_size(child) for child in node.children)


def plan_figma_frame(
    root: FrameNode | InstanceNode,
    *,
    width: int | None = None,
    height: int | None = None,
    clear: RgbBytes | None = None,
    assets: Mapping[str, str] | None = None,
    component_library: Any | None = None,
    variant_overrides: Mapping[str, Mapping[str, str]] | None = None,
    repeat_bindings: "Mapping[str, Any]" | None = None,
) -> FigmaScenePlan:
    """Walk a frame subtree in paint order and return its anchored paints.

    Shared visit-order contract for the runtime mapping
    (:func:`map_figma_frame_to_scene`) and the native codegen backend:
    both consume this plan, so the emitted draw sequence is identical by
    construction. Parameters mirror :func:`map_figma_frame_to_scene`.
    """
    if not isinstance(root, (FrameNode, InstanceNode)):
        raise ValueError("mapping root must be a FRAME or INSTANCE node")
    if root.box is None:
        raise ValueError("mapping root requires an absoluteBoundingBox")
    if repeat_bindings and component_library is None:
        raise ValueError("repeat_bindings require a component_library")

    logical_width = int(round(float(width if width is not None else root.box.width)))
    logical_height = int(round(float(height if height is not None else root.box.height)))
    if logical_width < 1 or logical_height < 1:
        raise ValueError("mapping root must have a non-empty size")

    origin_x = float(root.box.x)
    origin_y = float(root.box.y)
    root_fill = _first_visible_paint(root.fills)
    clear_color: RgbBytes = (
        _rgba_bytes(root_fill, root.opacity) if root_fill is not None else (0, 0, 0, 255)
    )
    if clear is not None:
        clear_color = tuple(int(channel) for channel in clear)  # type: ignore[assignment]

    stats = FigmaSceneStats()
    warnings: list[str] = []
    text_boxes: list[tuple[float, float, float, float]] = []
    paints: list[ScenePaint] = []
    skipped: list[SceneSkip] = []
    next_z = 1


    def emit(node: Any, kind_key: str, source: FigmaNode, origin_id: str) -> None:
        nonlocal next_z
        paints.append(ScenePaint(source=source, node=node, kind_key=kind_key, origin_id=origin_id))
        setattr(stats, kind_key, getattr(stats, kind_key) + 1)
        next_z += 1

    def visit(node: FigmaNode, origin_id: str = "") -> None:
        nonlocal next_z
        if not node.visible:
            stats.skipped_hidden += _subtree_size(node)
            return
        if node.box is None:
            warnings.append(f"skipped {node.kind.value} `{node.id}` without absoluteBoundingBox")
            stats.skipped_unsupported += 1
            skipped.append(SceneSkip(node.id, str(node.name), node.kind.value, "missing-box"))
            return

        x = float(node.box.x) - origin_x
        y = float(node.box.y) - origin_y
        width_px = float(node.box.width)
        height_px = float(node.box.height)

        asset = assets.get(node.id) if assets else None
        if asset is not None:
            emit(
                ImageNode(image_id=asset, x=x, y=y, width=width_px, height=height_px, z_index=next_z),
                "images",
                node,
                origin_id,
            )
            return

        if isinstance(node, InstanceNode) and not node.children and component_library is not None:
            requested = (variant_overrides or {}).get(node.id) if variant_overrides else None
            expanded = component_library.expand_instance(node, requested)
            if expanded is not None:
                visit(expanded, node.id if not origin_id else origin_id)
                return
            # Unresolvable instance: fall through to its own paints below.

        if isinstance(node, FigmaDocumentTextNode):
            typography = node.typography or Typography()
            emit(
                SceneTextNode(
                    node.characters,
                    x=x,
                    y=y,
                    font_family=_text_family(node),
                    font_size_px=float(typography.size),
                    color_rgba=_text_color(node),
                    z_index=next_z,
                    max_width_px=(
                        width_px
                        if width_px > 0 and typography.text_auto_resize not in ("WIDTH_AND_HEIGHT",)
                        else None
                    ),
                    line_height_px=typography.line_height_px,
                    letter_spacing_px=float(typography.letter_spacing),
                    font_weight=int(typography.weight),
                    align_horizontal=typography.align_horizontal,
                    align_vertical=typography.align_vertical,
                    box_width_px=width_px if width_px > 0 else None,
                    box_height_px=height_px if height_px > 0 else None,
                ),
                "texts",
                node,
                origin_id,
            )
            text_boxes.append((x, y, width_px, height_px))
            for child in node.children:
                visit(child, origin_id)
            return

        if node.kind in _VECTOR_ONLY_KINDS:
            warnings.append(f"skipped unsupported vector `{node.id}` ({node.name}); add it to the asset manifest")
            stats.skipped_unsupported += 1
            skipped.append(SceneSkip(node.id, str(node.name), node.kind.value, "unsupported-vector"))
            return

        if node.kind is NodeKind.ELLIPSE:
            if width_px != height_px:
                warnings.append(f"ellipse `{node.id}` is not square; rendered as a circle of the shorter axis")
            fill = _first_visible_paint(node.fills)
            stroke = _first_visible_paint(node.strokes)
            stroke_width = float(node.stroke_weight or 0.0)
            if fill is None:
                stats.skipped_unsupported += 1
                skipped.append(SceneSkip(node.id, str(node.name), node.kind.value, "ellipse-without-fill"))
                return
            emit(
                CircleNode(
                    cx=x + width_px / 2.0,
                    cy=y + height_px / 2.0,
                    radius=min(width_px, height_px) / 2.0,
                    fill_rgba=_rgba_bytes(fill, node.opacity),
                    z_index=next_z,
                    stroke_rgba=(
                        _rgba_bytes(stroke, node.opacity)
                        if stroke is not None and stroke_width > 0.0
                        else (0, 0, 0, 0)
                    ),
                    stroke_width=stroke_width if stroke is not None else 0.0,
                    stroke_align=node.stroke_align or "INSIDE",
                ),
                "circles",
                node,
                origin_id,
            )
            return

        if not isinstance(node, PaintedNode):
            # Slots, sections, component sets, and canvases are pure
            # containers in this mapping; recurse into children only.
            if render_repeat_rows(node, origin_id):
                return
            for child in node.children:
                visit(child, origin_id)
            return

        # Rect-like painted nodes: FRAME, GROUP, INSTANCE, COMPONENT, RECTANGLE.
        fill = _first_visible_paint(node.fills)
        stroke = _first_visible_paint(node.strokes)
        stroke_width = float(node.stroke_weight or 0.0)
        radius = 0.0
        if node.corner_radii is not None:
            if node.corner_radii.is_uniform:
                radius = float(node.corner_radii.top_left)
            else:
                radius = float(node.corner_radii.top_left)
                warnings.append(f"non-uniform corner radii on `{node.id}`; v1 renders the top-left radius")

        for effect in node.effects:
            if not effect.visible:
                continue
            emit(
                ShadowNode(
                    x=x,
                    y=y,
                    width=width_px,
                    height=height_px,
                    radius=radius,
                    color_rgba=(
                        _channel_byte(effect.color.r),
                        _channel_byte(effect.color.g),
                        _channel_byte(effect.color.b),
                        _channel_byte(effect.color.a),
                    ),
                    offset_x=float(effect.offset_x),
                    offset_y=float(effect.offset_y),
                    blur_radius=float(effect.radius),
                    spread=float(effect.spread),
                    z_index=next_z,
                ),
                "shadows",
                node,
                origin_id,
            )

        if fill is not None:
            color = _rgba_bytes(fill, node.opacity)
            if radius > 0.0 or (stroke is not None and stroke_width > 0.0):
                emit(
                    RoundedRectNode(
                        x=x,
                        y=y,
                        width=width_px,
                        height=height_px,
                        radius=radius,
                        color_rgba=color,
                        z_index=next_z,
                        stroke_rgba=(
                            _rgba_bytes(stroke, node.opacity)
                            if stroke is not None and stroke_width > 0.0
                            else (0, 0, 0, 0)
                        ),
                        stroke_width=stroke_width if stroke is not None else 0.0,
                        stroke_align=node.stroke_align or "INSIDE",
                    ),
                    "rounded_rects",
                    node,
                    origin_id,
                )
            else:
                emit(
                    RectNode(x=x, y=y, width=width_px, height=height_px, color_rgba=color, z_index=next_z),
                    "rects",
                    node,
                    origin_id,
                )

        if render_repeat_rows(node, origin_id):
            return
        for child in node.children:
            visit(child, origin_id)

    def render_repeat_rows(node: FigmaNode, origin_id: str) -> bool:
        if not repeat_bindings or node.id not in repeat_bindings or component_library is None:
            return False
        bound_rows = bind_repeat_region(node, repeat_bindings[node.id], component_library)
        if bound_rows is None:
            return False
        for row in bound_rows:
            visit(row, origin_id)
        return True

    for child in root.children:
        visit(child)

    return FigmaScenePlan(
        clear_color=clear_color,
        logical_size=(logical_width, logical_height),
        paints=tuple(paints),
        stats=stats,
        warnings=tuple(warnings),
        text_boxes=tuple(text_boxes),
        skipped=tuple(skipped),
    )


def map_figma_frame_to_scene(
    root: FrameNode | InstanceNode,
    *,
    width: int | None = None,
    height: int | None = None,
    clear: RgbBytes | None = None,
    assets: Mapping[str, str] | None = None,
    component_library: Any | None = None,
    variant_overrides: Mapping[str, Mapping[str, str]] | None = None,
    repeat_bindings: "Mapping[str, Any]" | None = None,
) -> FigmaSceneMapping:
    """Map a Figma frame (or instance) subtree into a SceneFrame of primitives.

    ``component_library`` (from ``figma_components.build_component_library``)
    expands collapsed instances — instances whose dump provides no
    children — into their selected component variant subtree; instances
    that already carry children keep them. ``variant_overrides`` maps an
    instance node id to render-time variant properties (e.g.
    ``{"State": "Hover"}``) for state switching at draw time.
    ``repeat_bindings`` maps a region node id (frame or slot) to bound
    records; the region's template instance sequence is replaced by one
    expanded, text-bound row per record (see
    ``docs/figma_binding_conventions.md``).
    """
    plan = plan_figma_frame(
        root,
        width=width,
        height=height,
        clear=clear,
        assets=assets,
        component_library=component_library,
        variant_overrides=variant_overrides,
        repeat_bindings=repeat_bindings,
    )
    nodes: list[Any] = [ClearNode(color_rgba=plan.clear_color)]
    nodes.extend(paint.node for paint in plan.paints)
    nodes = _clamp_row_titles_before_same_row_siblings(nodes)
    frame = SceneFrame(
        revision=1,
        logical_width=plan.logical_size[0],
        logical_height=plan.logical_size[1],
        display_width=plan.logical_size[0],
        display_height=plan.logical_size[1],
        ts_ns=0,
        nodes=tuple(nodes),
    )
    return FigmaSceneMapping(
        frame=frame,
        stats=plan.stats,
        warnings=plan.warnings,
        text_boxes=plan.text_boxes,
    )


def _clamp_row_titles_before_same_row_siblings(nodes: list[Any]) -> list[Any]:
    """Clamp row-title text boxes before their same-row timestamp siblings.

    The session rows' declared ``box_width_px`` reaches INTO the row's
    timestamp column (a title box 294.5 wide from x=18 ends at 312.5 while
    the '1m' timestamp sits at x=219), so a render lane clamping "within the
    box" still runs the title through its timestamp (Alec's Dec 13
    correction, measured on the live desktop render against the reference:
    the reference's titles end at ~207-210, before the 221+ timestamps).

    The rule: for a text node carrying a clamp box, a same-row text sibling
    (small, ≤ 40px wide, starting inside the declared box, vertically
    overlapping) clamps the box to ``sibling.x - title.x - 22`` — the gap
    is calibrated to the reference's own truncation point: the design's
    titles end ~14px of ink before the timestamp ink (207 vs 221), and the
    ellipsis/trailing-glyph ink overhangs the advance-based cut by ~10px
    at 13px Switzer, so a 22px advance gap reproduces the reference's cut
    exactly. The sibling's own box is never touched, and unclamped layouts
    are unchanged.
    """
    from dataclasses import replace as _replace

    texts = [(i, n) for i, n in enumerate(nodes) if isinstance(n, SceneTextNode)]
    clamped: dict[int, SceneTextNode] = {}
    for _i, title in texts:
        if title.box_width_px is None or title.box_width_px <= 0:
            continue
        box_right = title.x + float(title.box_width_px)
        title_height = float(title.box_height_px or 0.0) or float(title.font_size_px)
        for _j, sibling in texts:
            if sibling is title:
                continue
            sibling_width = float(sibling.box_width_px or sibling.font_size_px or 0.0)
            if sibling_width <= 0 or sibling_width > 40.0:
                continue
            if not (title.x < sibling.x < box_right):
                continue
            row_overlap = not (
                sibling.y + float(sibling.font_size_px) < title.y
                or sibling.y > title.y + title_height
            )
            if not row_overlap:
                continue
            effective = sibling.x - title.x - 22.0
            if effective < 40.0:
                effective = 40.0
            if effective < float(title.box_width_px):
                for index, candidate in texts:
                    if index in clamped:
                        continue
                    if candidate is title:
                        clamped[index] = _replace(title, box_width_px=effective)
                        break
            break
    # Component consistency (the 'Write a thesis...' case): session rows
    # share one component, but a row whose timestamp sibling did not
    # survive the instance expansion has nothing to clamp against locally —
    # it inherits the effective clamp derived by its identical-geometry
    # neighbors (same x, same declared box, same font size), the design's
    # uniform truncation point.
    derived: dict[tuple[float, float, float], float] = {}
    for node in clamped.values():
        key = (node.x, float(node.font_size_px))
        derived.setdefault(key, float(node.box_width_px))
    for index, node in clamped.items():
        nodes[index] = node
    for i, title in texts:
        if i in clamped or title.box_width_px is None or title.box_width_px <= 0:
            continue
        key = (title.x, float(title.font_size_px))
        if key in derived and derived[key] < float(title.box_width_px):
            nodes[i] = _replace(title, box_width_px=derived[key])
    return nodes


def _text_family(node: FigmaDocumentTextNode) -> str:
    family = (node.typography.family if node.typography else "").strip()
    return family or _DEFAULT_FONT_FAMILY


def _text_color(node: FigmaDocumentTextNode) -> RgbBytes:
    fill = _first_visible_paint(node.fills)
    if fill is None:
        return _DEFAULT_TEXT_COLOR
    return _rgba_bytes(fill, 1.0)


def _method_parameters(scene: Any, method: str) -> set[str] | None:
    try:
        return set(inspect.signature(getattr(scene, method)).parameters)
    except (AttributeError, TypeError, ValueError):
        return None


def _accepts(params: set[str] | None, name: str) -> bool:
    if params is None:
        return False
    return name in params or "kwargs" in params


def draw_figma_scene(scene: Any, mapping: FigmaSceneMapping) -> tuple[str, ...]:
    """Replay a mapping onto a SceneFrame-compatible target.

    Capability conventions mirror the web shim's ``SceneFrame.image``
    feature-detect pattern: methods that do not exist are skipped with a
    warning, and keyword-only extension parameters (stroke, line height,
    letter spacing, max width) are passed only when the target declares
    them (or accepts ``**kwargs``).
    """
    warnings: list[str] = []
    has_image = hasattr(scene, "image")
    has_shadow = hasattr(scene, "shadow")
    text_params = _method_parameters(scene, "text")
    rounded_params = _method_parameters(scene, "rounded_rect")
    circle_params = _method_parameters(scene, "circle")

    for node in mapping.frame.nodes:
        if isinstance(node, ClearNode):
            continue
        if isinstance(node, RectNode):
            scene.rect(x=node.x, y=node.y, width=node.width, height=node.height, color=node.color_rgba, z_index=node.z_index)
        elif isinstance(node, RoundedRectNode):
            kwargs: dict[str, Any] = {
                "x": node.x,
                "y": node.y,
                "width": node.width,
                "height": node.height,
                "radius": node.radius,
                "color": node.color_rgba,
                "z_index": node.z_index,
            }
            if _accepts(rounded_params, "stroke_width"):
                kwargs["stroke"] = node.stroke_rgba
                kwargs["stroke_width"] = node.stroke_width
            if _accepts(rounded_params, "stroke_align"):
                kwargs["stroke_align"] = node.stroke_align
            scene.rounded_rect(**kwargs)
        elif isinstance(node, CircleNode):
            kwargs = {"cx": node.cx, "cy": node.cy, "radius": node.radius, "fill": node.fill_rgba, "z_index": node.z_index}
            if _accepts(circle_params, "stroke_width"):
                kwargs["stroke"] = node.stroke_rgba
                kwargs["stroke_width"] = node.stroke_width
            if _accepts(circle_params, "stroke_align"):
                kwargs["stroke_align"] = node.stroke_align
            scene.circle(**kwargs)
        elif isinstance(node, SceneTextNode):
            kwargs = {
                "x": node.x,
                "y": node.y,
                "font_size_px": node.font_size_px,
                "color": node.color_rgba,
                "z_index": node.z_index,
            }
            if _accepts(text_params, "font_family"):
                kwargs["font_family"] = node.font_family
            if _accepts(text_params, "max_width_px"):
                kwargs["max_width_px"] = node.max_width_px
            if _accepts(text_params, "line_height_px"):
                kwargs["line_height_px"] = node.line_height_px
            if _accepts(text_params, "letter_spacing_px"):
                kwargs["letter_spacing_px"] = node.letter_spacing_px
            if _accepts(text_params, "font_weight"):
                kwargs["font_weight"] = node.font_weight
            if _accepts(text_params, "align_horizontal"):
                kwargs["align_horizontal"] = node.align_horizontal
                kwargs["align_vertical"] = node.align_vertical
                kwargs["box_width_px"] = node.box_width_px
                kwargs["box_height_px"] = node.box_height_px
            scene.text(node.text, **kwargs)
        elif isinstance(node, ImageNode):
            if not has_image:
                warnings.append(f"scene target has no image support; skipped asset `{node.image_id}`")
                continue
            scene.image(node.image_id, x=node.x, y=node.y, width=node.width, height=node.height, opacity=1.0, z_index=node.z_index)
        elif isinstance(node, ShadowNode):
            if not has_shadow:
                warnings.append("scene target has no shadow support; skipped a shadow layer")
                continue
            scene.shadow(
                x=node.x,
                y=node.y,
                width=node.width,
                height=node.height,
                radius=node.radius,
                color=node.color_rgba,
                offset_x=node.offset_x,
                offset_y=node.offset_y,
                blur_radius=node.blur_radius,
                spread=node.spread,
                z_index=node.z_index,
            )
    return tuple(warnings)