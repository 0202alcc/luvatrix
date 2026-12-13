"""Scene format v0: the Python emitter and parser for the Luvatrix scene format.

The Rust crate ``luvatrix-scene`` (RUST-01) owns the schema; this module is
the Python side of the authoring-to-runtime contract: the figma chain, the
codegen backend, and layout baking all emit scene v0 JSON through
``dumps_document``/``document_to_dict``, and tooling reads scenes back with
``loads_document``/``document_from_dict``.

The emission is a pure function layer over the frozen scene graph — no
runtime behavior changes for existing targets, and the web
``encode_scene_frame`` and Android JSON/LVXS encoders stay untouched (they
lower from the same nodes until their milestones retire them).

Determinism: every dict is built in the canonical field order (the same
order ``serde`` emits for the Rust types), and floats are normalized with
``float()`` so a caller passing ``x=10`` emits the same ``10.0`` the Rust
side does. Emission is therefore byte-identical for equal frames regardless
of how the caller constructed them.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

from luvatrix_core.core.scene_graph import (
    CircleNode,
    ClearNode,
    ImageNode,
    RectNode,
    RoundedRectNode,
    SceneFrame,
    ShaderRectNode,
    ShadowNode,
    TextNode,
)

SCENE_FORMAT_VERSION = 0

_PRESENTATION_MODES = ("crop_fit", "preserve_aspect", "stretch")


class SceneFormatError(ValueError):
    """A scene document violated the v0 format contract."""


def dumps_document(frame: SceneFrame) -> str:
    """Serialize a frame to the canonical pretty scene v0 JSON text."""
    return json.dumps(
        document_to_dict(frame),
        indent=2,
        ensure_ascii=False,
        allow_nan=False,
    )


def loads_document(text: str) -> SceneFrame:
    """Parse canonical scene v0 JSON text back into a validated ``SceneFrame``."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as err:
        raise SceneFormatError(f"invalid scene document JSON: {err}") from err
    return document_from_dict(payload)


def document_to_dict(frame: SceneFrame) -> dict[str, Any]:
    """Return the scene v0 payload dict for a frame, in canonical field order."""
    for label, value in (
        ("content_offset_x", frame.content_offset_x),
        ("content_offset_y", frame.content_offset_y),
    ):
        if not math.isfinite(value):
            raise SceneFormatError(f"{label} must be finite")
    presentation_mode = frame.presentation_mode
    _check_presentation_mode(presentation_mode)
    payload: dict[str, Any] = {
        "revision": int(frame.revision),
        "logical_width": int(frame.logical_width),
        "logical_height": int(frame.logical_height),
        "display_width": int(frame.display_width),
        "display_height": int(frame.display_height),
        "ts_ns": int(frame.ts_ns),
    }
    if presentation_mode is not None:
        payload["presentation_mode"] = presentation_mode
    payload["content_offset_x"] = float(frame.content_offset_x)
    payload["content_offset_y"] = float(frame.content_offset_y)
    payload["retained"] = bool(frame.retained)
    payload["nodes"] = [_node_to_dict(node) for node in frame.nodes]
    return {"version": SCENE_FORMAT_VERSION, "frame": payload}


def document_from_dict(payload: Any) -> SceneFrame:
    """Build a validated ``SceneFrame`` from a scene v0 payload dict."""
    if not isinstance(payload, dict):
        raise SceneFormatError("scene document must be a JSON object")
    version = payload.get("version")
    if version != SCENE_FORMAT_VERSION:
        raise SceneFormatError(
            f"unsupported scene format version: {version!r} (expected {SCENE_FORMAT_VERSION})"
        )
    frame_payload = payload.get("frame")
    if not isinstance(frame_payload, dict):
        raise SceneFormatError("scene document is missing the frame object")
    return _frame_from_dict(frame_payload)


def _frame_from_dict(payload: dict[str, Any]) -> SceneFrame:
    presentation_mode = payload.get("presentation_mode")
    _check_presentation_mode(presentation_mode)
    nodes_payload = payload.get("nodes", [])
    if not isinstance(nodes_payload, list):
        raise SceneFormatError("frame nodes must be a JSON array")
    nodes = tuple(_node_from_dict(entry, index) for index, entry in enumerate(nodes_payload))
    try:
        content_offset_x = float(payload.get("content_offset_x", 0.0))
        content_offset_y = float(payload.get("content_offset_y", 0.0))
        for label, value in (
            ("content_offset_x", content_offset_x),
            ("content_offset_y", content_offset_y),
        ):
            if not math.isfinite(value):
                raise SceneFormatError(f"{label} must be finite")
        return SceneFrame(
            revision=payload["revision"],
            logical_width=payload["logical_width"],
            logical_height=payload["logical_height"],
            display_width=payload["display_width"],
            display_height=payload["display_height"],
            ts_ns=payload["ts_ns"],
            presentation_mode=presentation_mode,
            content_offset_x=content_offset_x,
            content_offset_y=content_offset_y,
            retained=bool(payload.get("retained", False)),
            nodes=nodes,
        )
    except SceneFormatError:
        raise
    except KeyError as err:
        raise SceneFormatError(f"frame is missing the {err.args[0]!r} field") from err
    except ValueError as err:
        raise SceneFormatError(f"frame header is invalid: {err}") from err
    except (TypeError, OverflowError) as err:
        raise SceneFormatError(f"frame header has an invalid value: {err}") from err


def _check_presentation_mode(presentation_mode: Any) -> None:
    if presentation_mode is not None and presentation_mode not in _PRESENTATION_MODES:
        raise SceneFormatError(
            f"presentation_mode must be one of {', '.join(_PRESENTATION_MODES)}: "
            f"{presentation_mode!r}"
        )


def _node_from_dict(entry: Any, index: int) -> Any:
    if not isinstance(entry, dict):
        raise SceneFormatError(f"node #{index} must be a JSON object")
    node_type = entry.get("type")
    loader = _LOADERS.get(node_type) if isinstance(node_type, str) else None
    if loader is None:
        raise SceneFormatError(f"unsupported scene v0 node type: {node_type!r}")
    try:
        return loader(entry)
    except SceneFormatError:
        raise
    except KeyError as err:
        raise SceneFormatError(f"node #{index} is missing the {err.args[0]!r} field") from err
    except ValueError as err:
        raise SceneFormatError(f"node #{index}: {err}") from err
    except (TypeError, OverflowError) as err:
        raise SceneFormatError(f"node #{index}: {err}") from err


def node_to_dict(node: Any) -> dict[str, Any]:
    """Serialize one scene node to its canonical scene v0 wire dict.

    The same dumper the document emitter uses, exposed for scene-bundle
    emitters that write node arrays outside a full frame envelope (the
    RUST-09 prototype's base nodes and variant groups).
    """
    return _node_to_dict(node)


def _node_to_dict(node: Any) -> dict[str, Any]:
    dumper = _DUMPERS.get(type(node))
    if dumper is None:
        raise SceneFormatError(
            f"{type(node).__name__} is not part of scene format v0; "
            "runtime-only and 3D nodes stay on the existing renderers"
        )
    return dumper(node)


def _load_clear(entry: dict[str, Any]) -> ClearNode:
    return ClearNode(color_rgba=_rgba(entry, "color_rgba"))


def _load_shader_rect(entry: dict[str, Any]) -> ShaderRectNode:
    return ShaderRectNode(
        x=_float(entry["x"]),
        y=_float(entry["y"]),
        width=_float(entry["width"]),
        height=_float(entry["height"]),
        shader=entry.get("shader", "solid"),
        color_rgba=_rgba(entry, "color_rgba"),
        uniforms=tuple(_float(value) for value in entry.get("uniforms", ())),
        z_index=int(entry.get("z_index", 0)),
    )


def _load_rect(entry: dict[str, Any]) -> RectNode:
    return RectNode(
        x=_float(entry["x"]),
        y=_float(entry["y"]),
        width=_float(entry["width"]),
        height=_float(entry["height"]),
        color_rgba=_rgba(entry, "color_rgba"),
        z_index=int(entry.get("z_index", 0)),
    )


def _load_rounded_rect(entry: dict[str, Any]) -> RoundedRectNode:
    return RoundedRectNode(
        x=_float(entry["x"]),
        y=_float(entry["y"]),
        width=_float(entry["width"]),
        height=_float(entry["height"]),
        radius=_float(entry["radius"]),
        color_rgba=_rgba(entry, "color_rgba"),
        z_index=int(entry.get("z_index", 0)),
        stroke_rgba=_rgba(entry, "stroke_rgba"),
        stroke_width=_float(entry.get("stroke_width", 0.0)),
        stroke_align=entry.get("stroke_align", "INSIDE"),
    )


def _load_circle(entry: dict[str, Any]) -> CircleNode:
    return CircleNode(
        cx=_float(entry["cx"]),
        cy=_float(entry["cy"]),
        radius=_float(entry["radius"]),
        fill_rgba=_rgba(entry, "fill_rgba"),
        stroke_rgba=_rgba(entry, "stroke_rgba"),
        stroke_width=_float(entry.get("stroke_width", 0.0)),
        stroke_align=entry.get("stroke_align", "INSIDE"),
        z_index=int(entry.get("z_index", 0)),
    )


def _load_text(entry: dict[str, Any]) -> TextNode:
    return TextNode(
        text=entry["text"],
        x=_float(entry["x"]),
        y=_float(entry["y"]),
        font_family=entry.get("font_family", "Comic Mono"),
        font_size_px=_float(entry.get("font_size_px", 14.0)),
        color_rgba=_rgba(entry, "color_rgba"),
        z_index=int(entry.get("z_index", 0)),
        max_width_px=_optional_float(entry.get("max_width_px")),
        rotation_deg=_float(entry.get("rotation_deg", 0.0)),
        cache_key=entry.get("cache_key"),
        line_height_px=_optional_float(entry.get("line_height_px")),
        letter_spacing_px=_float(entry.get("letter_spacing_px", 0.0)),
        font_weight=int(entry.get("font_weight", 400)),
        align_horizontal=entry.get("align_horizontal", "LEFT"),
        align_vertical=entry.get("align_vertical", "TOP"),
        box_width_px=_optional_float(entry.get("box_width_px")),
        box_height_px=_optional_float(entry.get("box_height_px")),
    )


def _load_image(entry: dict[str, Any]) -> ImageNode:
    # The rgba payload is runtime data, not format data: scene v0
    # references images by id and asset table, exactly like the Rust schema.
    return ImageNode(
        image_id=entry["image_id"],
        x=_float(entry["x"]),
        y=_float(entry["y"]),
        width=_float(entry["width"]),
        height=_float(entry["height"]),
        z_index=int(entry.get("z_index", 0)),
    )


def _load_shadow(entry: dict[str, Any]) -> ShadowNode:
    return ShadowNode(
        x=_float(entry["x"]),
        y=_float(entry["y"]),
        width=_float(entry["width"]),
        height=_float(entry["height"]),
        radius=_float(entry["radius"]),
        color_rgba=_rgba(entry, "color_rgba"),
        offset_x=_float(entry.get("offset_x", 0.0)),
        offset_y=_float(entry.get("offset_y", 0.0)),
        blur_radius=_float(entry.get("blur_radius", 0.0)),
        spread=_float(entry.get("spread", 0.0)),
        z_index=int(entry.get("z_index", 0)),
    )


_LOADERS: dict[str, Callable[[dict[str, Any]], Any]] = {
    "clear": _load_clear,
    "shader_rect": _load_shader_rect,
    "rect": _load_rect,
    "rounded_rect": _load_rounded_rect,
    "circle": _load_circle,
    "text": _load_text,
    "image": _load_image,
    "shadow": _load_shadow,
}


def _dump_clear(node: ClearNode) -> dict[str, Any]:
    return {"type": "clear", "color_rgba": list(node.color_rgba)}


def _dump_shader_rect(node: ShaderRectNode) -> dict[str, Any]:
    return {
        "type": "shader_rect",
        "x": float(node.x),
        "y": float(node.y),
        "width": float(node.width),
        "height": float(node.height),
        "shader": node.shader,
        "color_rgba": list(node.color_rgba),
        "uniforms": [float(value) for value in node.uniforms],
        "z_index": int(node.z_index),
    }


def _dump_rect(node: RectNode) -> dict[str, Any]:
    return {
        "type": "rect",
        "x": float(node.x),
        "y": float(node.y),
        "width": float(node.width),
        "height": float(node.height),
        "color_rgba": list(node.color_rgba),
        "z_index": int(node.z_index),
    }


def _dump_rounded_rect(node: RoundedRectNode) -> dict[str, Any]:
    return {
        "type": "rounded_rect",
        "x": float(node.x),
        "y": float(node.y),
        "width": float(node.width),
        "height": float(node.height),
        "radius": float(node.radius),
        "color_rgba": list(node.color_rgba),
        "z_index": int(node.z_index),
        "stroke_rgba": list(node.stroke_rgba),
        "stroke_width": float(node.stroke_width),
        "stroke_align": node.stroke_align,
    }


def _dump_circle(node: CircleNode) -> dict[str, Any]:
    return {
        "type": "circle",
        "cx": float(node.cx),
        "cy": float(node.cy),
        "radius": float(node.radius),
        "fill_rgba": list(node.fill_rgba),
        "stroke_rgba": list(node.stroke_rgba),
        "stroke_width": float(node.stroke_width),
        "stroke_align": node.stroke_align,
        "z_index": int(node.z_index),
    }


def _dump_text(node: TextNode) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "text",
        "text": node.text,
        "x": float(node.x),
        "y": float(node.y),
        "font_family": node.font_family,
        "font_size_px": float(node.font_size_px),
        "color_rgba": list(node.color_rgba),
        "z_index": int(node.z_index),
    }
    if node.max_width_px is not None:
        payload["max_width_px"] = float(node.max_width_px)
    payload["rotation_deg"] = float(node.rotation_deg)
    if node.cache_key is not None:
        payload["cache_key"] = node.cache_key
    if node.line_height_px is not None:
        payload["line_height_px"] = float(node.line_height_px)
    payload["letter_spacing_px"] = float(node.letter_spacing_px)
    payload["font_weight"] = int(node.font_weight)
    payload["align_horizontal"] = node.align_horizontal
    payload["align_vertical"] = node.align_vertical
    if node.box_width_px is not None:
        payload["box_width_px"] = float(node.box_width_px)
    if node.box_height_px is not None:
        payload["box_height_px"] = float(node.box_height_px)
    return payload


def _dump_image(node: ImageNode) -> dict[str, Any]:
    # Deliberately omit the rgba payload: images travel by id.
    return {
        "type": "image",
        "image_id": node.image_id,
        "x": float(node.x),
        "y": float(node.y),
        "width": float(node.width),
        "height": float(node.height),
        "z_index": int(node.z_index),
    }


def _dump_shadow(node: ShadowNode) -> dict[str, Any]:
    return {
        "type": "shadow",
        "x": float(node.x),
        "y": float(node.y),
        "width": float(node.width),
        "height": float(node.height),
        "radius": float(node.radius),
        "color_rgba": list(node.color_rgba),
        "offset_x": float(node.offset_x),
        "offset_y": float(node.offset_y),
        "blur_radius": float(node.blur_radius),
        "spread": float(node.spread),
        "z_index": int(node.z_index),
    }


_DUMPERS: dict[type, Callable[[Any], dict[str, Any]]] = {
    ClearNode: _dump_clear,
    ShaderRectNode: _dump_shader_rect,
    RectNode: _dump_rect,
    RoundedRectNode: _dump_rounded_rect,
    CircleNode: _dump_circle,
    TextNode: _dump_text,
    ImageNode: _dump_image,
    ShadowNode: _dump_shadow,
}


def _float(value: Any) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise SceneFormatError(f"expected a number, got {value!r}")
    return float(value)


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    return _float(value)


def _rgba(entry: dict[str, Any], key: str) -> tuple[int, int, int, int]:
    channels = entry.get(key)
    if not isinstance(channels, list) or len(channels) != 4:
        raise SceneFormatError("RGBA color must have exactly 4 channels")
    for channel in channels:
        if not isinstance(channel, int) or isinstance(channel, bool):
            raise SceneFormatError(f"RGBA channel must be an integer, got {channel!r}")
    return (channels[0], channels[1], channels[2], channels[3])