"""Binary scene encoding v1 (RUST-11, resolved D7): the Python-side gate.

Every behavior mirrors the Rust suite (rust/luvatrix-scene/tests/binary.rs):
- byte-exact round-trip for every node type and frame-header field;
- byte parity with the committed fixture ``all_nodes.bin`` — the fixture
  the Rust suite also pins, so the two encoders can never drift;
- strict, fail-closed malformed-input rejection;
- determinism: equal documents encode to equal bytes.
"""

from __future__ import annotations

import struct
import unittest
from pathlib import Path

from luvatrix_core.core.scene_binary import (
    BINARY_ENCODING_VERSION,
    HEADER_LEN,
    MAGIC,
    dumps_document_binary,
    loads_document_binary,
)
from luvatrix_core.core.scene_format import loads_document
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

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_JSON = ROOT / "rust" / "luvatrix-scene" / "tests" / "fixtures" / "all_nodes.json"
FIXTURE_BIN = FIXTURE_JSON.with_suffix(".bin")


def _full_node_frame() -> SceneFrame:
    return SceneFrame(
        revision=7,
        logical_width=390,
        logical_height=844,
        display_width=390,
        display_height=844,
        ts_ns=1234567890,
        presentation_mode="crop_fit",
        content_offset_x=4.5,
        content_offset_y=-12.25,
        retained=True,
        nodes=(
            ClearNode((1, 2, 3, 255)),
            ShaderRectNode(0, 0, 390.5, 844.25, shader="full_suite_background", uniforms=(0.5, -1.5)),
            RectNode(1, 2, 30, 40, (4, 5, 6, 255), z_index=1),
            RoundedRectNode(12, 12, 200, 80, 16, (255, 255, 255, 255), z_index=2, stroke_rgba=(0, 0, 0, 51), stroke_width=1.5),
            CircleNode(50.5, 60.5, 12, fill_rgba=(0, 122, 255, 255), stroke_rgba=(0, 0, 0, 0), stroke_width=2, z_index=3),
            TextNode(
                "Hello scene",
                x=12,
                y=120,
                font_size_px=14,
                color_rgba=(255, 255, 255, 255),
                z_index=4,
                max_width_px=200,
                rotation_deg=-90,
                cache_key="text-key",
                line_height_px=18,
                letter_spacing_px=0.5,
                font_weight=700,
                align_horizontal="CENTER",
                align_vertical="CENTER",
                box_width_px=240,
                box_height_px=30,
            ),
            ImageNode("icon-close", 300, 12, 24, 24, z_index=5),
            ShadowNode(12, 12, 200, 80, 16, (0, 0, 0, 77), offset_x=1, offset_y=4, blur_radius=12, spread=0.5, z_index=6),
        ),
    )


class SceneBinaryTests(unittest.TestCase):
    def test_roundtrip_preserves_every_node_type_and_header_field(self) -> None:
        frame = _full_node_frame()
        payload = dumps_document_binary(frame)
        decoded = loads_document_binary(payload)
        self.assertEqual(decoded, frame)

    def test_roundtrip_covers_all_presentation_modes_and_defaults(self) -> None:
        import dataclasses

        for mode in (None, "crop_fit", "preserve_aspect", "stretch"):
            with self.subTest(mode=mode):
                base = _full_node_frame()
                frame = dataclasses.replace(
                    base,
                    presentation_mode=mode,
                    retained=False,
                    content_offset_x=0.0,
                    content_offset_y=0.0,
                    nodes=(
                        *base.nodes[:5],
                        TextNode("plain", x=1, y=2, color_rgba=(0, 0, 0, 255)),
                        base.nodes[6],
                        base.nodes[7],
                    ),
                )
                payload = dumps_document_binary(frame)
                self.assertEqual(loads_document_binary(payload), frame)

    def test_payload_carries_magic_version_and_header_fields(self) -> None:
        frame = _full_node_frame()
        payload = dumps_document_binary(frame)
        self.assertEqual(payload[:4], MAGIC)
        self.assertEqual(payload[4], BINARY_ENCODING_VERSION)
        self.assertEqual(payload[5], 1)  # presentation tag: crop_fit
        self.assertEqual(payload[6], 1)  # retained
        self.assertEqual(payload[7], 0)  # reserved byte
        revision, = struct.unpack_from("<q", payload, 8)
        node_count, = struct.unpack_from("<I", payload, 72)
        self.assertEqual(revision, 7)
        self.assertEqual(node_count, len(frame.nodes))
        self.assertGreaterEqual(len(payload), HEADER_LEN)

    def test_deterministic_encoding(self) -> None:
        frame = _full_node_frame()
        self.assertEqual(dumps_document_binary(frame), dumps_document_binary(frame))

    def test_fixture_parity_with_committed_bin(self) -> None:
        frame = loads_document(FIXTURE_JSON.read_text(encoding="utf-8"))
        payload = dumps_document_binary(frame)
        pinned = FIXTURE_BIN.read_bytes()
        self.assertEqual(payload, pinned, "the Python and Rust encoders must agree byte-for-byte")
        self.assertEqual(loads_document_binary(pinned), frame)

    def test_rejects_bad_magic(self) -> None:
        payload = bytearray(dumps_document_binary(_full_node_frame()))
        payload[0] = ord("X")
        with self.assertRaises(ValueError):
            loads_document_binary(bytes(payload))

    def test_rejects_unsupported_encoding_version(self) -> None:
        payload = bytearray(dumps_document_binary(_full_node_frame()))
        payload[4] = 2
        with self.assertRaises(ValueError):
            loads_document_binary(bytes(payload))

    def test_rejects_nonzero_reserved_byte(self) -> None:
        payload = bytearray(dumps_document_binary(_full_node_frame()))
        payload[7] = 1
        with self.assertRaises(ValueError):
            loads_document_binary(bytes(payload))

    def test_rejects_truncated_payload(self) -> None:
        payload = dumps_document_binary(_full_node_frame())
        for cut in (0, 3, HEADER_LEN - 1, len(payload) - 1):
            with self.subTest(cut=cut):
                with self.assertRaises(ValueError):
                    loads_document_binary(payload[:cut])

    def test_rejects_trailing_bytes(self) -> None:
        payload = dumps_document_binary(_full_node_frame()) + b"\x00"
        with self.assertRaises(ValueError):
            loads_document_binary(payload)

    def test_rejects_unknown_node_tag(self) -> None:
        payload = bytearray(dumps_document_binary(_full_node_frame()))
        payload[HEADER_LEN] = 200
        with self.assertRaises(ValueError):
            loads_document_binary(bytes(payload))

    def test_rejects_node_count_mismatch(self) -> None:
        payload = bytearray(dumps_document_binary(_full_node_frame()))
        declared = struct.unpack_from("<I", payload, 72)[0]
        struct.pack_into("<I", payload, 72, declared + 1)
        with self.assertRaises(ValueError):
            loads_document_binary(bytes(payload))

    def test_decode_validates_semantics_like_the_json_path(self) -> None:
        # The Python constructors reject invalid documents up front, so the
        # binary-only smuggling vector is a tampered payload: patch the
        # header's revision (fixed offset 8) to a negative value — the
        # JSON-path validators must refuse it on decode just the same.
        payload = bytearray(dumps_document_binary(_full_node_frame()))
        struct.pack_into("<q", payload, 8, -1)
        with self.assertRaises(ValueError):
            loads_document_binary(bytes(payload))


if __name__ == "__main__":
    unittest.main()