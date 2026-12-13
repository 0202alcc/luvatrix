"""Binary scene encoding v1 (resolved D7) — the Python side of the wire format.

The LVXS successor: a strict, deterministic, little-endian byte container
for the same scene-format-v0 documents the JSON emitter produces
(:mod:`luvatrix_core.core.scene_format`). The Android path routes the FULL
scene through it (``AndroidNativeSceneTarget`` hands the presenter the
document payload instead of the lossy 5-primitive JSON/LVXS packet —
rounded rects, images, and shadows ride the wire for the first time), and
the Rust runtime decodes it in ``luvatrix_scene::binary``. The committed
fixture ``rust/luvatrix-scene/tests/fixtures/all_nodes.bin`` pins the two
implementations byte-for-byte so they can never drift.

Layout, field orders, and the strict fail-closed decode rules are specified
in ``rust/luvatrix-scene/src/binary.rs``; this module is the mirror.
Serialization reuses the JSON emitter's validation and canonicalization
(``document_to_dict`` / ``document_from_dict``) so the two encodings can
never disagree about what a valid document is.
"""

from __future__ import annotations

import struct
from typing import Any

from luvatrix_core.core.scene_format import (
    SCENE_FORMAT_VERSION,
    SceneFormatError,
    document_from_dict,
    document_to_dict,
)
from luvatrix_core.core.scene_graph import SceneFrame

MAGIC = b"LUSC"
BINARY_ENCODING_VERSION = 1
HEADER_LEN = 76

_HEADER = struct.Struct("<4sBBBBqqqqqqddI")
_FIXED = struct.Struct("<q")
_DOUBLE = struct.Struct("<d")
_U32 = struct.Struct("<I")

_PRESENTATION_TAGS = {None: 0, "crop_fit": 1, "preserve_aspect": 2, "stretch": 3}
_PRESENTATION_NAMES = {tag: name for name, tag in _PRESENTATION_TAGS.items()}
_SHADER_TAGS = {"solid": 0, "full_suite_background": 1}
_SHADER_NAMES = {tag: name for name, tag in _SHADER_TAGS.items()}
_ALIGN_H_TAGS = {"LEFT": 0, "CENTER": 1, "RIGHT": 2, "JUSTIFIED": 3}
_ALIGN_H_NAMES = {tag: name for name, tag in _ALIGN_H_TAGS.items()}
_ALIGN_V_TAGS = {"TOP": 0, "CENTER": 1, "BOTTOM": 2}
_ALIGN_V_NAMES = {tag: name for name, tag in _ALIGN_V_TAGS.items()}


def dumps_document_binary(frame: SceneFrame) -> bytes:
    """Serialize a frame to the canonical binary encoding v1 payload.

    Validation and canonicalization run through :func:`document_to_dict`
    (offsets finite, presentation modes legal, floats normalized) — the
    same gate the JSON emitter applies, so the two encodings share one
    definition of a valid document.
    """
    return _encode_document(document_to_dict(frame))


def loads_document_binary(payload: bytes) -> SceneFrame:
    """Parse and validate a binary v1 payload back into a ``SceneFrame``.

    Strict and fail-closed, mirroring the Rust decoder: the whole payload
    must be consumed by exactly the declared node records, and the decoded
    document then runs the full JSON-path loaders and validators.
    """
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise SceneFormatError("binary scene payload must be a bytes-like object")
    reader = _Reader(bytes(payload))
    return document_from_dict(_decode_document(reader))


def _encode_document(payload: dict[str, Any]) -> bytes:
    if payload.get("version") != SCENE_FORMAT_VERSION:
        raise SceneFormatError(
            f"binary v1 encodes scene format v0 documents only (got version {payload.get('version')!r})"
        )
    frame = payload["frame"]
    nodes = frame["nodes"]
    out = bytearray()
    out += _HEADER.pack(
        MAGIC,
        BINARY_ENCODING_VERSION,
        _PRESENTATION_TAGS[frame.get("presentation_mode")],
        1 if frame.get("retained") else 0,
        0,
        int(frame["revision"]),
        int(frame["logical_width"]),
        int(frame["logical_height"]),
        int(frame["display_width"]),
        int(frame["display_height"]),
        int(frame["ts_ns"]),
        float(frame["content_offset_x"]),
        float(frame["content_offset_y"]),
        len(nodes),
    )
    for node in nodes:
        _encode_node(out, node)
    return bytes(out)


def _put_str(out: bytearray, text: str) -> None:
    encoded = text.encode("utf-8")
    out += _U32.pack(len(encoded))
    out += encoded


def _put_opt_f64(out: bytearray, value: float | None) -> None:
    if value is None:
        out.append(0)
    else:
        out.append(1)
        out += _DOUBLE.pack(float(value))


def _put_opt_str(out: bytearray, value: str | None) -> None:
    if value is None:
        out.append(0)
    else:
        out.append(1)
        _put_str(out, str(value))


def _put_rgba(out: bytearray, rgba: Any) -> None:
    values = list(rgba)
    if len(values) != 4:
        raise SceneFormatError("rgba fields must carry exactly four components")
    out.extend(int(value) & 0xFF for value in values)


def _encode_node(out: bytearray, node: dict[str, Any]) -> None:
    node_type = node.get("type")
    if node_type == "clear":
        out.append(1)
        _put_rgba(out, node["color_rgba"])
    elif node_type == "shader_rect":
        out.append(2)
        out += _DOUBLE.pack(float(node["x"]))
        out += _DOUBLE.pack(float(node["y"]))
        out += _DOUBLE.pack(float(node["width"]))
        out += _DOUBLE.pack(float(node["height"]))
        out.append(_SHADER_TAGS[node.get("shader", "solid")])
        _put_rgba(out, node["color_rgba"])
        uniforms = [float(value) for value in node.get("uniforms", ())]
        out += _U32.pack(len(uniforms))
        for uniform in uniforms:
            out += _DOUBLE.pack(uniform)
        out += _FIXED.pack(int(node.get("z_index", 0)))
    elif node_type == "rect":
        out.append(3)
        out += _DOUBLE.pack(float(node["x"]))
        out += _DOUBLE.pack(float(node["y"]))
        out += _DOUBLE.pack(float(node["width"]))
        out += _DOUBLE.pack(float(node["height"]))
        _put_rgba(out, node["color_rgba"])
        out += _FIXED.pack(int(node.get("z_index", 0)))
    elif node_type == "rounded_rect":
        out.append(4)
        out += _DOUBLE.pack(float(node["x"]))
        out += _DOUBLE.pack(float(node["y"]))
        out += _DOUBLE.pack(float(node["width"]))
        out += _DOUBLE.pack(float(node["height"]))
        out += _DOUBLE.pack(float(node["radius"]))
        _put_rgba(out, node["color_rgba"])
        out += _FIXED.pack(int(node.get("z_index", 0)))
        _put_rgba(out, node["stroke_rgba"])
        out += _DOUBLE.pack(float(node.get("stroke_width", 0.0)))
    elif node_type == "circle":
        out.append(5)
        out += _DOUBLE.pack(float(node["cx"]))
        out += _DOUBLE.pack(float(node["cy"]))
        out += _DOUBLE.pack(float(node["radius"]))
        _put_rgba(out, node["fill_rgba"])
        _put_rgba(out, node["stroke_rgba"])
        out += _DOUBLE.pack(float(node.get("stroke_width", 0.0)))
        out += _FIXED.pack(int(node.get("z_index", 0)))
    elif node_type == "text":
        out.append(6)
        _put_str(out, str(node["text"]))
        out += _DOUBLE.pack(float(node["x"]))
        out += _DOUBLE.pack(float(node["y"]))
        _put_str(out, str(node.get("font_family", "Comic Mono")))
        out += _DOUBLE.pack(float(node.get("font_size_px", 14.0)))
        _put_rgba(out, node["color_rgba"])
        out += _FIXED.pack(int(node.get("z_index", 0)))
        _put_opt_f64(out, node.get("max_width_px"))
        out += _DOUBLE.pack(float(node.get("rotation_deg", 0.0)))
        _put_opt_str(out, node.get("cache_key"))
        _put_opt_f64(out, node.get("line_height_px"))
        out += _DOUBLE.pack(float(node.get("letter_spacing_px", 0.0)))
        out += _FIXED.pack(int(node.get("font_weight", 400)))
        out.append(_ALIGN_H_TAGS[node.get("align_horizontal", "LEFT")])
        out.append(_ALIGN_V_TAGS[node.get("align_vertical", "TOP")])
        _put_opt_f64(out, node.get("box_width_px"))
        _put_opt_f64(out, node.get("box_height_px"))
    elif node_type == "image":
        out.append(7)
        _put_str(out, str(node["image_id"]))
        out += _DOUBLE.pack(float(node["x"]))
        out += _DOUBLE.pack(float(node["y"]))
        out += _DOUBLE.pack(float(node["width"]))
        out += _DOUBLE.pack(float(node["height"]))
        out += _FIXED.pack(int(node.get("z_index", 0)))
    elif node_type == "shadow":
        out.append(8)
        out += _DOUBLE.pack(float(node["x"]))
        out += _DOUBLE.pack(float(node["y"]))
        out += _DOUBLE.pack(float(node["width"]))
        out += _DOUBLE.pack(float(node["height"]))
        out += _DOUBLE.pack(float(node["radius"]))
        _put_rgba(out, node["color_rgba"])
        out += _DOUBLE.pack(float(node.get("offset_x", 0.0)))
        out += _DOUBLE.pack(float(node.get("offset_y", 0.0)))
        out += _DOUBLE.pack(float(node.get("blur_radius", 0.0)))
        out += _DOUBLE.pack(float(node.get("spread", 0.0)))
        out += _FIXED.pack(int(node.get("z_index", 0)))
    else:
        raise SceneFormatError(f"unsupported scene v0 node type: {node_type!r}")


class _Reader:
    """Strict little-endian cursor: every read either yields a complete
    value or raises with the field that was truncated."""

    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self._offset = 0

    def _take(self, count: int, what: str) -> bytes:
        if self._offset + count > len(self._payload):
            raise SceneFormatError(
                f"binary scene payload truncated: {what} needs {count} bytes, "
                f"{len(self._payload) - self._offset} left"
            )
        slice_ = self._payload[self._offset : self._offset + count]
        self._offset += count
        return slice_

    def u8(self, what: str) -> int:
        return self._take(1, what)[0]

    def u32(self, what: str) -> int:
        return _U32.unpack(self._take(4, what))[0]

    def i64(self, what: str) -> int:
        return _FIXED.unpack(self._take(8, what))[0]

    def f64(self, what: str) -> float:
        return _DOUBLE.unpack(self._take(8, what))[0]

    def rgba(self, what: str) -> list[int]:
        return list(self._take(4, what))

    def string(self, what: str) -> str:
        length = self.u32(what)
        raw = self._take(length, what)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as err:
            raise SceneFormatError(f"{what} is not valid UTF-8") from err

    def opt_f64(self, what: str) -> float | None:
        tag = self.u8(what)
        if tag == 0:
            return None
        if tag == 1:
            return self.f64(what)
        raise SceneFormatError(f"invalid option tag for {what}: {tag}")

    def opt_str(self, what: str) -> str | None:
        tag = self.u8(what)
        if tag == 0:
            return None
        if tag == 1:
            return self.string(what)
        raise SceneFormatError(f"invalid option tag for {what}: {tag}")

    def require_consumed(self) -> None:
        if self._offset != len(self._payload):
            raise SceneFormatError(
                f"binary scene payload has {len(self._payload) - self._offset} trailing bytes"
            )


def _decode_document(reader: _Reader) -> dict[str, Any]:
    magic = reader._take(4, "magic")
    if magic != MAGIC:
        raise SceneFormatError(f"binary scene magic mismatch: {magic!r} (expected {MAGIC!r})")
    version = reader.u8("encoding version")
    if version != BINARY_ENCODING_VERSION:
        raise SceneFormatError(
            f"unsupported binary encoding version: {version} (expected {BINARY_ENCODING_VERSION})"
        )
    presentation_tag = reader.u8("presentation mode tag")
    presentation_mode = _PRESENTATION_NAMES.get(presentation_tag)
    if presentation_tag != 0 and presentation_mode is None:
        raise SceneFormatError(f"unknown presentation mode tag: {presentation_tag}")
    retained = reader.u8("retained flag")
    if retained not in (0, 1):
        raise SceneFormatError(f"invalid retained flag: {retained}")
    reserved = reader.u8("reserved byte")
    if reserved != 0:
        raise SceneFormatError(f"reserved header byte must be zero, got {reserved}")

    frame: dict[str, Any] = {
        "revision": reader.i64("revision"),
        "logical_width": reader.i64("logical_width"),
        "logical_height": reader.i64("logical_height"),
        "display_width": reader.i64("display_width"),
        "display_height": reader.i64("display_height"),
        "ts_ns": reader.i64("ts_ns"),
    }
    if presentation_mode is not None:
        frame["presentation_mode"] = presentation_mode
    frame["content_offset_x"] = reader.f64("content_offset_x")
    frame["content_offset_y"] = reader.f64("content_offset_y")
    frame["retained"] = retained == 1
    node_count = reader.u32("node count")
    frame["nodes"] = [_decode_node(reader) for _ in range(node_count)]
    reader.require_consumed()
    return {"version": SCENE_FORMAT_VERSION, "frame": frame}


def _decode_node(reader: _Reader) -> dict[str, Any]:
    tag = reader.u8("node tag")
    if tag == 1:
        return {"type": "clear", "color_rgba": reader.rgba("clear color")}
    if tag == 2:
        node: dict[str, Any] = {
            "type": "shader_rect",
            "x": reader.f64("shader_rect x"),
            "y": reader.f64("shader_rect y"),
            "width": reader.f64("shader_rect width"),
            "height": reader.f64("shader_rect height"),
        }
        shader_tag = reader.u8("shader tag")
        shader = _SHADER_NAMES.get(shader_tag)
        if shader is None:
            raise SceneFormatError(f"unknown shader tag: {shader_tag}")
        node["shader"] = shader
        node["color_rgba"] = reader.rgba("shader_rect color")
        uniform_count = reader.u32("uniform count")
        node["uniforms"] = [reader.f64("uniform") for _ in range(uniform_count)]
        node["z_index"] = reader.i64("shader_rect z_index")
        return node
    if tag == 3:
        return {
            "type": "rect",
            "x": reader.f64("rect x"),
            "y": reader.f64("rect y"),
            "width": reader.f64("rect width"),
            "height": reader.f64("rect height"),
            "color_rgba": reader.rgba("rect color"),
            "z_index": reader.i64("rect z_index"),
        }
    if tag == 4:
        return {
            "type": "rounded_rect",
            "x": reader.f64("rounded_rect x"),
            "y": reader.f64("rounded_rect y"),
            "width": reader.f64("rounded_rect width"),
            "height": reader.f64("rounded_rect height"),
            "radius": reader.f64("rounded_rect radius"),
            "color_rgba": reader.rgba("rounded_rect color"),
            "z_index": reader.i64("rounded_rect z_index"),
            "stroke_rgba": reader.rgba("rounded_rect stroke"),
            "stroke_width": reader.f64("rounded_rect stroke_width"),
        }
    if tag == 5:
        return {
            "type": "circle",
            "cx": reader.f64("circle cx"),
            "cy": reader.f64("circle cy"),
            "radius": reader.f64("circle radius"),
            "fill_rgba": reader.rgba("circle fill"),
            "stroke_rgba": reader.rgba("circle stroke"),
            "stroke_width": reader.f64("circle stroke_width"),
            "z_index": reader.i64("circle z_index"),
        }
    if tag == 6:
        text_node: dict[str, Any] = {
            "type": "text",
            "text": reader.string("text"),
            "x": reader.f64("text x"),
            "y": reader.f64("text y"),
            "font_family": reader.string("text font_family"),
            "font_size_px": reader.f64("text font_size_px"),
            "color_rgba": reader.rgba("text color"),
            "z_index": reader.i64("text z_index"),
        }
        max_width = reader.opt_f64("text max_width_px")
        text_node["rotation_deg"] = reader.f64("text rotation_deg")
        cache_key = reader.opt_str("text cache_key")
        line_height = reader.opt_f64("text line_height_px")
        text_node["letter_spacing_px"] = reader.f64("text letter_spacing_px")
        text_node["font_weight"] = reader.i64("text font_weight")
        align_h_tag = reader.u8("text align_horizontal tag")
        align_horizontal = _ALIGN_H_NAMES.get(align_h_tag)
        if align_horizontal is None:
            raise SceneFormatError(f"unknown text align_horizontal tag: {align_h_tag}")
        text_node["align_horizontal"] = align_horizontal
        align_v_tag = reader.u8("text align_vertical tag")
        align_vertical = _ALIGN_V_NAMES.get(align_v_tag)
        if align_vertical is None:
            raise SceneFormatError(f"unknown text align_vertical tag: {align_v_tag}")
        text_node["align_vertical"] = align_vertical
        box_width = reader.opt_f64("text box_width_px")
        box_height = reader.opt_f64("text box_height_px")
        if max_width is not None:
            text_node["max_width_px"] = max_width
        if cache_key is not None:
            text_node["cache_key"] = cache_key
        if line_height is not None:
            text_node["line_height_px"] = line_height
        if box_width is not None:
            text_node["box_width_px"] = box_width
        if box_height is not None:
            text_node["box_height_px"] = box_height
        return text_node
    if tag == 7:
        return {
            "type": "image",
            "image_id": reader.string("image_id"),
            "x": reader.f64("image x"),
            "y": reader.f64("image y"),
            "width": reader.f64("image width"),
            "height": reader.f64("image height"),
            "z_index": reader.i64("image z_index"),
        }
    if tag == 8:
        return {
            "type": "shadow",
            "x": reader.f64("shadow x"),
            "y": reader.f64("shadow y"),
            "width": reader.f64("shadow width"),
            "height": reader.f64("shadow height"),
            "radius": reader.f64("shadow radius"),
            "color_rgba": reader.rgba("shadow color"),
            "offset_x": reader.f64("shadow offset_x"),
            "offset_y": reader.f64("shadow offset_y"),
            "blur_radius": reader.f64("shadow blur_radius"),
            "spread": reader.f64("shadow spread"),
            "z_index": reader.i64("shadow z_index"),
        }
    raise SceneFormatError(f"unknown binary scene node tag: {tag}")