"""Figma web primitive mapping tests (figma-3).

Covers the doc-model-to-scene mapping module, the scene vocabulary it
needs (TextNode line height + letter spacing, RoundedRectNode strokes,
ShadowNode layers), the CPU rasterizer's rendering of those primitives,
the web command-buffer encoding of them, the target-agnostic draw
dispatcher, and the numeric parity gate tool. Fixtures stay
hand-derived from the frozen Assistant page inventory; the parity
metrics are asserted numerically only (no image artifacts).
"""

from __future__ import annotations

import importlib.util
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from luvatrix_core.core.figma_document import parse_figma_document
from luvatrix_core.core.figma_scene import (
    FigmaSceneMapping,
    FigmaSceneStats,
    draw_figma_scene,
    map_figma_frame_to_scene,
)
from luvatrix_core.core.font_fallback import fallback_font_paths
from luvatrix_core.core.scene_graph import (
    ClearNode,
    CircleNode,
    ImageNode,
    RectNode,
    RoundedRectNode,
    SceneFrame,
    ShadowNode,
    TextNode as SceneTextNode,
)
from luvatrix_core.core.scene_rasterizer import rasterize_scene_frame
from luvatrix_core.platform.web.command_buffer import (
    OP_IMAGE,
    OP_SHADOW,
    encode_scene_frame,
)

ROOT = Path(__file__).resolve().parents[1]
GATE_MODULE_PATH = ROOT / "tools" / "figma_parity_gate.py"


def _load_parity_gate_module():
    spec = importlib.util.spec_from_file_location("figma_parity_gate_for_test", GATE_MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _rgba_from_hex(hex_color: str) -> dict[str, float]:
    value = hex_color.lstrip("#")
    alpha = int(value[6:8], 16) / 255.0 if len(value) == 8 else 1.0
    return {
        "r": int(value[0:2], 16) / 255.0,
        "g": int(value[2:4], 16) / 255.0,
        "b": int(value[4:6], 16) / 255.0,
        "a": alpha,
    }


def _solid(hex_color: str) -> dict[str, object]:
    return {"type": "SOLID", "visible": True, "opacity": 1.0, "color": _rgba_from_hex(hex_color)}


def _drop_shadow(offset_y: float, radius: float, spread: float) -> dict[str, object]:
    return {
        "type": "DROP_SHADOW",
        "visible": True,
        "color": _rgba_from_hex("#0000000D"),
        "offset": {"x": 0, "y": offset_y},
        "radius": radius,
        "spread": spread,
    }


def _figma_frame_document() -> dict[str, object]:
    """REST-shape slice of the Assistant Main page frame (2388:41817)."""
    return {
        "name": "Nomic Platform v3",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "2388:41815",
                    "name": "- Assistant",
                    "type": "CANVAS",
                    "background": [_solid("#fafaf9")],
                    "children": [
                        {
                            "id": "2388:41817",
                            "name": "Main page",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#fafaf9")],
                            "children": [
                                {
                                    "id": "6387:10178",
                                    "name": "Sidebar",
                                    "type": "INSTANCE",
                                    "componentId": "6387:10162",
                                    "absoluteBoundingBox": {"x": 0, "y": 0, "width": 256, "height": 1080},
                                    "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                                    "fills": [_solid("#ffffff")],
                                    "strokes": [_solid("#bec0bf")],
                                    "strokeWeight": 0.5,
                                    "strokeAlign": "INSIDE",
                                    "children": [],
                                },
                                {
                                    "id": "2388:41824",
                                    "name": "Welcome fellow, nice to see you. What’s new?",
                                    "type": "TEXT",
                                    "absoluteBoundingBox": {"x": 810, "y": 424, "width": 488, "height": 32},
                                    "relativeTransform": [[1, 0, 810], [0, 1, 424]],
                                    "characters": "Welcome fellow, nice to see you. What’s new?",
                                    "style": {
                                        "fontFamily": "Switzer",
                                        "fontWeight": 600,
                                        "fontSize": 24,
                                        "lineHeightPx": 32,
                                        "letterSpacing": -2,
                                        "textAlignHorizontal": "CENTER",
                                        "textAlignVertical": "CENTER",
                                        "textCase": "ORIGINAL",
                                    },
                                    "fills": [_solid("#262b27")],
                                },
                                {
                                    "id": "2388:41825",
                                    "name": "AI form container",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 810, "y": 488, "width": 596, "height": 92},
                                    "relativeTransform": [[1, 0, 810], [0, 1, 488]],
                                    "fills": [_solid("#ffffff")],
                                    "cornerRadius": 8,
                                    "effects": [_drop_shadow(4, 6, -4), _drop_shadow(10, 15, -3)],
                                    "children": [
                                        {
                                            "id": "I2388:41825;10821:11800",
                                            "name": "Ask anything",
                                            "type": "TEXT",
                                            "absoluteBoundingBox": {"x": 818, "y": 500, "width": 400, "height": 20},
                                            "relativeTransform": [[1, 0, 8], [0, 1, 12]],
                                            "characters": "Ask anything, or type @ for tools",
                                            "style": {
                                                "fontFamily": "Switzer",
                                                "fontWeight": 500,
                                                "fontSize": 12,
                                                "lineHeightPx": 20,
                                                "letterSpacing": 0,
                                                "textAlignHorizontal": "LEFT",
                                                "textAlignVertical": "CENTER",
                                                "textCase": "ORIGINAL",
                                            },
                                            "fills": [_solid("#2e343099")],
                                        }
                                    ],
                                },
                                {
                                    "id": "2388:41829",
                                    "name": "list-checks",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 100, "y": 100, "width": 16, "height": 16},
                                    "relativeTransform": [[1, 0, 100], [0, 1, 100]],
                                    "fills": [_solid("#262b27")],
                                },
                                {
                                    "id": "2388:42121",
                                    "name": "dot",
                                    "type": "ELLIPSE",
                                    "absoluteBoundingBox": {"x": 200, "y": 120, "width": 2, "height": 2},
                                    "relativeTransform": [[1, 0, 200], [0, 1, 120]],
                                    "fills": [_solid("#48816d")],
                                },
                                {
                                    "id": "2388:42100",
                                    "name": "badge",
                                    "type": "RECTANGLE",
                                    "absoluteBoundingBox": {"x": 300, "y": 140, "width": 62, "height": 24},
                                    "relativeTransform": [[1, 0, 300], [0, 1, 140]],
                                    "fills": [_solid("#ca8a04")],
                                    "rectangleCornerRadii": [12, 12, 0, 0],
                                },
                                {
                                    "id": "2388:41826",
                                    "name": "predefined",
                                    "type": "FRAME",
                                    "visible": False,
                                    "absoluteBoundingBox": {"x": 500, "y": 200, "width": 200, "height": 100},
                                    "relativeTransform": [[1, 0, 500], [0, 1, 200]],
                                    "children": [
                                        {
                                            "id": "2388:41830",
                                            "name": "Tasks in a queue",
                                            "type": "TEXT",
                                            "absoluteBoundingBox": {"x": 536, "y": 200, "width": 105, "height": 20},
                                            "relativeTransform": [[1, 0, 36], [0, 1, 0]],
                                            "characters": "Tasks in a queue",
                                            "style": {"fontFamily": "Switzer", "fontWeight": 500, "fontSize": 12},
                                            "fills": [_solid("#262b27")],
                                        }
                                    ],
                                },
                                {
                                    "id": "2388:42021",
                                    "name": "Vector 7",
                                    "type": "VECTOR",
                                    "absoluteBoundingBox": {"x": 600, "y": 260, "width": 0, "height": 20},
                                    "relativeTransform": [[1, 0, 600], [0, 1, 260]],
                                    "fills": [_solid("#bec0bf")],
                                },
                                {
                                    "id": "I6387:10127;10821:10671",
                                    "name": "Tree",
                                    "type": "SLOT",
                                    "absoluteBoundingBox": {"x": 256, "y": 52, "width": 111, "height": 32},
                                    "relativeTransform": [[1, 0, 256], [0, 1, 52]],
                                    "children": [
                                        {
                                            "id": "I6387:10127;10821:11764",
                                            "name": "_Project selection",
                                            "type": "INSTANCE",
                                            "componentId": "6387:10110",
                                            "absoluteBoundingBox": {"x": 276, "y": 62, "width": 111, "height": 32},
                                            "relativeTransform": [[1, 0, 20], [0, 1, 10]],
                                            "fills": [_solid("#f1f1ea")],
                                            "children": [],
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                }
            ],
        },
        "components": {
            "6387:10162": {"key": "c-sidebar", "name": "Sidebar", "componentSetId": "6387:10161"},
        },
        "componentSets": {
            "6387:10161": {"key": "s-sidebar", "name": "Sidebar"},
        },
    }


def _mapping() -> tuple[Any, FigmaSceneMapping]:
    document = parse_figma_document(_figma_frame_document())
    root = document.find_by_id("2388:41817")
    assert root is not None
    mapping = map_figma_frame_to_scene(
        root,
        assets={"2388:41829": "assets/icons/list-checks.svg"},
    )
    return document, mapping


class FigmaSceneMappingTests(unittest.TestCase):
    def test_mapping_produces_scene_frame_with_clear_from_root_fill(self) -> None:
        _, mapping = _mapping()

        frame = mapping.frame
        self.assertEqual(frame.logical_width, 1920)
        self.assertEqual(frame.logical_height, 1080)
        clear = frame.nodes[0]
        self.assertIsInstance(clear, ClearNode)
        self.assertEqual(clear.color_rgba, (250, 250, 249, 255))

    def test_mapping_emits_primitives_in_paint_order(self) -> None:
        _, mapping = _mapping()

        nodes = mapping.frame.nodes
        self.assertEqual(len(nodes), 11)
        self.assertEqual(
            [type(node) for node in nodes],
            [
                ClearNode,
                RoundedRectNode,  # sidebar
                SceneTextNode,    # welcome
                ShadowNode,       # form shadow layer 1
                ShadowNode,       # form shadow layer 2
                RoundedRectNode,  # form
                SceneTextNode,    # placeholder
                ImageNode,        # icon asset
                CircleNode,       # dot
                RoundedRectNode,  # badge
                RectNode,         # slot child instance (slot itself paints nothing)
            ],
        )
        z_indices = [node.z_index for node in nodes if hasattr(node, "z_index")]
        self.assertEqual(z_indices, sorted(z_indices))

    def test_slot_containers_recurse_without_painting(self) -> None:
        _, mapping = _mapping()

        rects = [n for n in mapping.frame.nodes if isinstance(n, RectNode)]
        self.assertEqual(len(rects), 1)
        child = rects[0]
        self.assertEqual((child.x, child.y, child.width, child.height), (276.0, 62.0, 111.0, 32.0))
        self.assertEqual(child.color_rgba, (241, 241, 234, 255))

    def test_mapped_z_order_puts_shadows_beneath_their_box(self) -> None:
        _, mapping = _mapping()

        nodes = list(mapping.frame.nodes)
        shadows = [n for n in nodes if isinstance(n, ShadowNode)]
        form = next(
            n for n in nodes if isinstance(n, RoundedRectNode) and n.width == 596 and n.height == 92
        )
        self.assertTrue(all(shadow.z_index < form.z_index for shadow in shadows))

    def test_frame_fill_maps_to_rounded_rect_with_stroke(self) -> None:
        _, mapping = _mapping()

        sidebar = next(
            n
            for n in mapping.frame.nodes
            if isinstance(n, RoundedRectNode) and n.width == 256 and n.height == 1080
        )
        self.assertEqual((sidebar.x, sidebar.y), (0.0, 0.0))
        self.assertEqual(sidebar.radius, 0.0)
        self.assertEqual(sidebar.color_rgba, (255, 255, 255, 255))
        self.assertEqual(sidebar.stroke_rgba, (190, 192, 191, 255))
        self.assertEqual(sidebar.stroke_width, 0.5)

    def test_text_maps_switzer_typography_with_wrap_and_spacing(self) -> None:
        _, mapping = _mapping()

        texts = [n for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertEqual(len(texts), 2)
        welcome = texts[0]
        self.assertEqual(welcome.text, "Welcome fellow, nice to see you. What’s new?")
        self.assertEqual((welcome.x, welcome.y), (810.0, 424.0))
        self.assertEqual(welcome.font_family, "Switzer")
        self.assertEqual(welcome.font_size_px, 24.0)
        self.assertEqual(welcome.color_rgba, (38, 43, 39, 255))
        self.assertEqual(welcome.max_width_px, 488.0)
        self.assertEqual(welcome.line_height_px, 32.0)
        self.assertEqual(welcome.letter_spacing_px, -2.0)
        self.assertEqual(welcome.font_weight, 600)
        self.assertEqual(welcome.align_horizontal, "CENTER")
        self.assertEqual(welcome.align_vertical, "CENTER")
        self.assertEqual(welcome.box_width_px, 488.0)
        self.assertEqual(welcome.box_height_px, 32.0)

        placeholder = texts[1]
        self.assertEqual(placeholder.font_size_px, 12.0)
        self.assertEqual(placeholder.color_rgba, (46, 52, 48, 153))
        self.assertEqual(placeholder.letter_spacing_px, 0.0)
        self.assertEqual(placeholder.line_height_px, 20.0)
        self.assertEqual(placeholder.max_width_px, 400.0)
        self.assertEqual(placeholder.font_weight, 500)
        self.assertEqual(placeholder.align_horizontal, "LEFT")
        self.assertEqual(placeholder.align_vertical, "CENTER")
        self.assertEqual(placeholder.box_width_px, 400.0)
        self.assertEqual(placeholder.box_height_px, 20.0)

    def test_auto_width_texts_do_not_wrap_at_box_width(self) -> None:
        data = _figma_frame_document()
        welcome = (
            data["document"]["children"][0]["children"][0]["children"][1]
        )
        assert isinstance(welcome, dict)
        welcome["style"]["textAutoResize"] = "WIDTH_AND_HEIGHT"
        document = parse_figma_document(data)
        root = document.find_by_id("2388:41817")
        assert root is not None
        mapping = map_figma_frame_to_scene(root)
        texts = [n for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertEqual(texts[0].max_width_px, None)
        # Fixed-height texts still wrap at the box width.
        self.assertEqual(texts[1].max_width_px, 400.0)

    def test_effects_map_to_shadow_layers(self) -> None:
        _, mapping = _mapping()

        shadows = [n for n in mapping.frame.nodes if isinstance(n, ShadowNode)]
        self.assertEqual(len(shadows), 2)
        first, second = shadows
        self.assertEqual((first.x, first.y, first.width, first.height), (810.0, 488.0, 596.0, 92.0))
        self.assertEqual(first.radius, 8.0)
        self.assertEqual(first.color_rgba, (0, 0, 0, 13))
        self.assertEqual((first.offset_x, first.offset_y), (0.0, 4.0))
        self.assertEqual(first.blur_radius, 6.0)
        self.assertEqual(first.spread, -4.0)
        self.assertEqual((second.offset_y, second.blur_radius, second.spread), (10.0, 15.0, -3.0))

    def test_asset_manifest_nodes_map_to_images(self) -> None:
        _, mapping = _mapping()

        images = [n for n in mapping.frame.nodes if isinstance(n, ImageNode)]
        self.assertEqual(len(images), 1)
        icon = images[0]
        self.assertEqual(icon.image_id, "assets/icons/list-checks.svg")
        self.assertEqual((icon.x, icon.y, icon.width, icon.height), (100.0, 100.0, 16.0, 16.0))

    def test_ellipse_maps_to_circle(self) -> None:
        _, mapping = _mapping()

        circles = [n for n in mapping.frame.nodes if isinstance(n, CircleNode)]
        self.assertEqual(len(circles), 1)
        dot = circles[0]
        self.assertEqual((dot.cx, dot.cy, dot.radius), (201.0, 121.0, 1.0))
        self.assertEqual(dot.fill_rgba, (72, 129, 109, 255))

    def test_non_uniform_radii_warn_and_use_first_corner(self) -> None:
        _, mapping = _mapping()

        badge = next(
            n
            for n in mapping.frame.nodes
            if isinstance(n, RoundedRectNode) and n.width == 62 and n.height == 24
        )
        self.assertEqual(badge.radius, 12.0)
        self.assertTrue(any("non-uniform" in warning for warning in mapping.warnings))

    def test_hidden_subtrees_are_skipped_and_counted(self) -> None:
        _, mapping = _mapping()

        self.assertEqual(mapping.stats.skipped_hidden, 2)
        # Hidden frame has no fill anyway; its visible child text must not appear.
        texts = [n.text for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertNotIn("Tasks in a queue", texts)

    def test_unsupported_vectors_warn_and_skip(self) -> None:
        _, mapping = _mapping()

        self.assertEqual(mapping.stats.skipped_unsupported, 1)
        self.assertTrue(any("2388:42021" in warning for warning in mapping.warnings))

    def test_stats_and_text_boxes(self) -> None:
        _, mapping = _mapping()

        self.assertEqual(
            mapping.stats,
            FigmaSceneStats(
                rects=1,
                rounded_rects=3,
                circles=1,
                texts=2,
                images=1,
                shadows=2,
                skipped_hidden=2,
                skipped_unsupported=1,
            ),
        )
        self.assertEqual(mapping.text_boxes, ((810.0, 424.0, 488.0, 32.0), (818.0, 500.0, 400.0, 20.0)))

    def test_mapping_root_must_be_frame_or_instance(self) -> None:
        document = parse_figma_document(_figma_frame_document())
        canvas = document.canvases()[0]
        with self.assertRaises(ValueError):
            map_figma_frame_to_scene(canvas)


class ScenePrimitiveValidationTests(unittest.TestCase):
    def test_text_node_accepts_line_height_and_letter_spacing(self) -> None:
        node = SceneTextNode(
            "hi",
            x=1.0,
            y=2.0,
            font_family="Switzer",
            font_size_px=24.0,
            line_height_px=32.0,
            letter_spacing_px=-2.0,
        )
        self.assertEqual(node.line_height_px, 32.0)
        self.assertEqual(node.letter_spacing_px, -2.0)

    def test_text_node_rejects_non_positive_line_height(self) -> None:
        with self.assertRaises(ValueError):
            SceneTextNode("hi", x=1.0, y=2.0, line_height_px=0.0)

    def test_rounded_rect_accepts_stroke_fields(self) -> None:
        node = RoundedRectNode(
            x=0.0,
            y=0.0,
            width=10.0,
            height=10.0,
            radius=4.0,
            color_rgba=(255, 255, 255, 255),
            stroke_rgba=(190, 192, 191, 255),
            stroke_width=0.5,
        )
        self.assertEqual(node.stroke_rgba, (190, 192, 191, 255))
        self.assertEqual(node.stroke_width, 0.5)

    def test_rounded_rect_rejects_negative_stroke_width(self) -> None:
        with self.assertRaises(ValueError):
            RoundedRectNode(
                x=0.0,
                y=0.0,
                width=10.0,
                height=10.0,
                radius=4.0,
                color_rgba=(255, 255, 255, 255),
                stroke_width=-1.0,
            )

    def test_text_node_accepts_weight_alignment_and_box(self) -> None:
        node = SceneTextNode(
            "hi",
            x=1.0,
            y=2.0,
            font_family="Switzer",
            font_size_px=24.0,
            font_weight=600,
            align_horizontal="CENTER",
            align_vertical="CENTER",
            box_width_px=488.0,
            box_height_px=32.0,
        )
        self.assertEqual(node.font_weight, 600)
        self.assertEqual(node.align_horizontal, "CENTER")
        self.assertEqual(node.align_vertical, "CENTER")
        self.assertEqual(node.box_width_px, 488.0)
        self.assertEqual(node.box_height_px, 32.0)

    def test_text_node_rejects_bad_alignment_and_box(self) -> None:
        with self.assertRaises(ValueError):
            SceneTextNode("hi", x=1.0, y=2.0, align_horizontal="DIAGONAL")
        with self.assertRaises(ValueError):
            SceneTextNode("hi", x=1.0, y=2.0, align_vertical="MIDDLE")
        with self.assertRaises(ValueError):
            SceneTextNode("hi", x=1.0, y=2.0, box_width_px=0.0)
        with self.assertRaises(ValueError):
            SceneTextNode("hi", x=1.0, y=2.0, font_weight=0)

    def test_shadow_node_validates_geometry(self) -> None:
        node = ShadowNode(
            x=810.0,
            y=488.0,
            width=596.0,
            height=92.0,
            radius=8.0,
            color_rgba=(0, 0, 0, 13),
            offset_x=0.0,
            offset_y=4.0,
            blur_radius=6.0,
            spread=-4.0,
        )
        self.assertEqual(node.blur_radius, 6.0)
        with self.assertRaises(ValueError):
            ShadowNode(x=0.0, y=0.0, width=-1.0, height=10.0, radius=0.0, color_rgba=(0, 0, 0, 13))
        with self.assertRaises(ValueError):
            ShadowNode(x=0.0, y=0.0, width=1.0, height=10.0, radius=0.0, color_rgba=(0, 0, 0, 13), blur_radius=-2.0)


def _frame_for(nodes: tuple, width: int = 400, height: int = 300) -> SceneFrame:
    return SceneFrame(
        revision=1,
        logical_width=width,
        logical_height=height,
        display_width=width,
        display_height=height,
        ts_ns=1,
        nodes=nodes,
    )


_WHITE_CLEAR = ClearNode(color_rgba=(255, 255, 255, 255))


@unittest.skipIf(not fallback_font_paths(), "no fallback fonts on this host")
class SceneRasterizerPrimitiveTests(unittest.TestCase):
    def _render(self, nodes: tuple, width: int = 400, height: int = 300):
        import numpy as np

        out = rasterize_scene_frame(_frame_for(nodes, width=width, height=height))
        return np.asarray(out)

    def test_letter_spacing_widens_text_ink(self) -> None:
        plain = self._render((_WHITE_CLEAR, SceneTextNode("WWWW", x=10, y=10, font_size_px=24, color_rgba=(0, 0, 0, 255))))
        spaced = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode("WWWW", x=10, y=10, font_size_px=24, color_rgba=(0, 0, 0, 255), letter_spacing_px=10.0),
            )
        )

        def ink_width(image):
            import numpy as np

            ink = (image[:, :, :3] < 200).any(axis=2)
            rows, cols = ink.nonzero()
            return cols.max() - cols.min()

        self.assertGreater(ink_width(spaced), ink_width(plain) + 20)

    def test_max_width_wraps_into_multiple_lines(self) -> None:
        wrapped = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode(
                    "alpha beta gamma delta",
                    x=10,
                    y=10,
                    font_size_px=16,
                    color_rgba=(0, 0, 0, 255),
                    max_width_px=60.0,
                    line_height_px=20.0,
                ),
            )
        )
        single = self._render(
            (_WHITE_CLEAR, SceneTextNode("alpha beta gamma delta", x=10, y=10, font_size_px=16, color_rgba=(0, 0, 0, 255)))
        )

        def ink_height(image):
            import numpy as np

            ink = (image[:, :, :3] < 200).any(axis=2)
            rows, _cols = ink.nonzero()
            return rows.max() - rows.min()

        self.assertGreater(ink_height(wrapped), ink_height(single) + 20)

    def test_line_height_grows_wrapped_line_gap(self) -> None:
        tall = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode(
                    "alpha beta gamma delta",
                    x=10,
                    y=10,
                    font_size_px=16,
                    color_rgba=(0, 0, 0, 255),
                    max_width_px=60.0,
                    line_height_px=40.0,
                ),
            )
        )
        tight = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode(
                    "alpha beta gamma delta",
                    x=10,
                    y=10,
                    font_size_px=16,
                    color_rgba=(0, 0, 0, 255),
                    max_width_px=60.0,
                    line_height_px=12.0,
                ),
            )
        )

        def ink_height(image):
            import numpy as np

            ink = (image[:, :, :3] < 200).any(axis=2)
            rows, _cols = ink.nonzero()
            return rows.max() - rows.min()

        self.assertGreater(ink_height(tall), ink_height(tight) + 20)

    def test_rounded_rect_stroke_paints_edge_band(self) -> None:
        render = self._render(
            (
                _WHITE_CLEAR,
                RoundedRectNode(
                    x=20,
                    y=20,
                    width=100,
                    height=60,
                    radius=6.0,
                    color_rgba=(255, 0, 0, 255),
                    stroke_rgba=(0, 0, 255, 255),
                    stroke_width=4.0,
                ),
            )
        )
        edge_pixel = render[int(20 + 2), int(20 + 30)]
        center_pixel = render[int(20 + 30), int(20 + 50)]
        self.assertGreater(edge_pixel[2], edge_pixel[0], "stroke band should be blue, not red")
        self.assertGreater(center_pixel[0], center_pixel[2], "interior should stay red")

    def test_vertical_centering_places_ink_around_box_center(self) -> None:
        top = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode("WW", x=20, y=40, font_size_px=24, color_rgba=(0, 0, 0, 255), line_height_px=32.0, align_vertical="TOP", box_height_px=60.0),
            )
        )
        centered = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode("WW", x=20, y=40, font_size_px=24, color_rgba=(0, 0, 0, 255), line_height_px=32.0, align_vertical="CENTER", box_height_px=60.0),
            )
        )

        def ink_top(image):
            import numpy as np

            ink = (image[:, :, :3] < 200).any(axis=2)
            rows, _cols = ink.nonzero()
            return int(rows.min())

        self.assertGreater(ink_top(top), 43)
        self.assertLess(ink_top(top), 52)
        # Figma centers the line box with half-leading over the font's own
        # line height (ascent+descent+gap ~= 1.32em for a typical face):
        # baseline = 40 + (60-32)/2 + (32-31.68)/2 + 23.5 -> cap ink ~61-62.
        self.assertGreater(ink_top(centered), 55)
        self.assertLess(ink_top(centered), 75)

    def test_horizontal_centering_places_ink_around_box_center(self) -> None:
        left = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode("WW", x=20, y=40, font_size_px=24, color_rgba=(0, 0, 0, 255), align_horizontal="LEFT", box_width_px=300.0),
            )
        )
        centered = self._render(
            (
                _WHITE_CLEAR,
                SceneTextNode("WW", x=20, y=40, font_size_px=24, color_rgba=(0, 0, 0, 255), align_horizontal="CENTER", box_width_px=300.0),
            )
        )

        def ink_left(image):
            import numpy as np

            ink = (image[:, :, :3] < 200).any(axis=2)
            _rows, cols = ink.nonzero()
            return int(cols.min())

        self.assertEqual(ink_left(left), 20)
        self.assertGreater(ink_left(centered), 110)
        self.assertLess(ink_left(centered), 160)

    def test_font_weight_resolves_weight_hinted_files(self) -> None:
        import os
        import shutil
        import tempfile
        from unittest import mock

        from luvatrix_core.core import font_fallback as ff

        with tempfile.TemporaryDirectory() as raw_dir:
            font_dir = Path(raw_dir)
            source = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Phosphor.ttf"
            regular = font_dir / "ParityFamily-Regular.ttf"
            bold = font_dir / "ParityFamily-Bold.ttf"
            shutil.copyfile(source, regular)
            shutil.copyfile(source, bold)

            with mock.patch.dict(os.environ, {"LUVATRIX_FONT_DIRS": str(font_dir)}):
                ff._CHAIN_CACHE.clear()
                chain_regular = ff.get_font_chain("ParityFamily", 24, weight=400)
                chain_bold = ff.get_font_chain("ParityFamily", 24, weight=700)
                ff._CHAIN_CACHE.clear()

            regular_path = Path(chain_regular.primary.pil.path)
            bold_path = Path(chain_bold.primary.pil.path)
            self.assertEqual(regular_path.name, "ParityFamily-Regular.ttf")
            self.assertEqual(bold_path.name, "ParityFamily-Bold.ttf")

    def test_shadow_node_darkens_area_below_the_box(self) -> None:
        render = self._render(
            (
                _WHITE_CLEAR,
                ShadowNode(
                    x=100,
                    y=100,
                    width=100,
                    height=40,
                    radius=8.0,
                    color_rgba=(0, 0, 0, 90),
                    offset_x=0.0,
                    offset_y=8.0,
                    blur_radius=6.0,
                ),
                RoundedRectNode(x=100, y=100, width=100, height=40, radius=8.0, color_rgba=(255, 255, 255, 255)),
            )
        )
        below_box = render[int(100 + 40 + 4), int(100 + 50)]
        above_shadow = render[int(100 - 20), int(100 + 50)]
        self.assertLess(int(below_box[0]), 250, "shadow should darken pixels below the box")
        self.assertGreater(int(above_shadow[0]), 250, "pixels far above the shadow stay clean")


class WebCommandBufferEncodingTests(unittest.TestCase):
    def test_text_encoding_carries_line_height_and_letter_spacing(self) -> None:
        encoded = encode_scene_frame(
            _frame_for(
                (
                    SceneTextNode(
                        "hello",
                        x=10,
                        y=20,
                        font_family="Switzer",
                        font_size_px=24,
                        color_rgba=(38, 43, 39, 255),
                        max_width_px=200.0,
                        line_height_px=32.0,
                        letter_spacing_px=-2.0,
                        font_weight=600,
                        align_horizontal="CENTER",
                        align_vertical="CENTER",
                        box_width_px=488.0,
                        box_height_px=32.0,
                    ),
                )
            )
        )
        self.assertEqual(len(encoded.headers), 5)
        floats = encoded.floats
        self.assertEqual(
            floats,
            [
                10.0,
                20.0,
                24.0,
                38 / 255,
                43 / 255,
                39 / 255,
                1.0,
                200.0,
                0.0,
                32.0,
                -2.0,
                488.0,
                32.0,
                1.0,
                1.0,
                600.0,
            ],
        )

    def test_rounded_rect_encoding_carries_stroke(self) -> None:
        encoded = encode_scene_frame(
            _frame_for(
                (
                    RoundedRectNode(
                        x=1,
                        y=2,
                        width=10,
                        height=20,
                        radius=8.0,
                        color_rgba=(255, 255, 255, 255),
                        stroke_rgba=(190, 192, 191, 255),
                        stroke_width=0.5,
                    ),
                )
            )
        )
        self.assertEqual(
            encoded.floats,
            [1.0, 2.0, 10.0, 20.0, 8.0, 1.0, 1.0, 1.0, 1.0, 190 / 255, 192 / 255, 191 / 255, 1.0, 0.5],
        )

    def test_shadow_node_encodes_shadow_opcode(self) -> None:
        encoded = encode_scene_frame(
            _frame_for(
                (
                    ShadowNode(
                        x=100,
                        y=488,
                        width=596,
                        height=92,
                        radius=8.0,
                        color_rgba=(0, 0, 0, 13),
                        offset_x=0.0,
                        offset_y=4.0,
                        blur_radius=6.0,
                        spread=-4.0,
                    ),
                )
            )
        )
        self.assertEqual(encoded.headers[0], OP_SHADOW)
        self.assertEqual(
            encoded.floats,
            [100.0, 488.0, 596.0, 92.0, 8.0, 0.0, 0.0, 0.0, 13 / 255, 0.0, 4.0, 6.0, -4.0],
        )

    def test_image_node_encodes_image_opcode_with_asset(self) -> None:
        encoded = encode_scene_frame(
            _frame_for(
                (
                    ImageNode(image_id="assets/icons/send.svg", x=0, y=0, width=16, height=16),
                )
            )
        )
        self.assertEqual(encoded.headers[0], OP_IMAGE)
        self.assertEqual(encoded.floats, [0.0, 0.0, 16.0, 16.0, 1.0])
        self.assertIn("assets/icons/send.svg", encoded.strings)


@dataclass
class _RecordingScene:
    calls: list[tuple] = field(default_factory=list)

    def __getattr__(self, name: str):
        def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))

        return record

    def rect(self, **kwargs) -> None:
        self.calls.append(("rect", (), kwargs))

    def rounded_rect(self, **kwargs) -> None:
        self.calls.append(("rounded_rect", (), kwargs))

    def circle(self, **kwargs) -> None:
        self.calls.append(("circle", (), kwargs))

    def text(self, text, **kwargs) -> None:
        self.calls.append(("text", (text,), kwargs))

    def image(self, asset, **kwargs) -> None:
        self.calls.append(("image", (asset,), kwargs))

    def shadow(self, **kwargs) -> None:
        self.calls.append(("shadow", (), kwargs))


class SceneDrawDispatcherTests(unittest.TestCase):
    def test_draw_dispatches_each_primitive_to_scene_methods(self) -> None:
        _, mapping = _mapping()
        scene = _RecordingScene()

        warnings = draw_figma_scene(scene, mapping)

        self.assertEqual(warnings, ())
        names = [call[0] for call in scene.calls]
        self.assertNotIn("clear", names)
        self.assertEqual(names.count("rounded_rect"), 3)
        self.assertEqual(names.count("rect"), 1)
        self.assertEqual(names.count("text"), 2)
        self.assertEqual(names.count("circle"), 1)
        first_text = next(call for call in scene.calls if call[0] == "text")
        self.assertEqual(first_text[1][0], "Welcome fellow, nice to see you. What’s new?")
        self.assertEqual(first_text[2]["font_family"], "Switzer")
        self.assertEqual(first_text[2]["max_width_px"], 488.0)

    def test_draw_feature_detects_image_and_shadow_capabilities(self) -> None:
        _, mapping = _mapping()

        class NoImageNoShadow:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def rect(self, **kwargs) -> None:
                self.calls.append("rect")

            def rounded_rect(self, **kwargs) -> None:
                self.calls.append("rounded_rect")

            def circle(self, **kwargs) -> None:
                self.calls.append("circle")

            def text(self, text, **kwargs) -> None:
                self.calls.append("text")

        scene = NoImageNoShadow()
        warnings = draw_figma_scene(scene, mapping)
        self.assertTrue(any("image" in warning for warning in warnings))
        self.assertTrue(any("shadow" in warning for warning in warnings))
        self.assertEqual(scene.calls.count("rect") + scene.calls.count("rounded_rect"), 4)

    def test_draw_passes_stroke_and_shadow_parameters_when_supported(self) -> None:
        recording = _RecordingScene()
        _, mapping = _mapping()

        warnings = draw_figma_scene(recording, mapping)
        self.assertEqual(warnings, ())

        shadow_calls = [call for call in recording.calls if call[0] == "shadow"]
        self.assertEqual(len(shadow_calls), 2)
        self.assertEqual(shadow_calls[0][2]["offset_y"], 4.0)
        self.assertEqual(shadow_calls[0][2]["blur_radius"], 6.0)
        image_calls = [call for call in recording.calls if call[0] == "image"]
        self.assertEqual(len(image_calls), 1)
        self.assertEqual(image_calls[0][1][0], "assets/icons/list-checks.svg")
        sidebar = next(call for call in recording.calls if call[0] == "rounded_rect" and call[2].get("height") == 1080.0)
        self.assertEqual(sidebar[2]["stroke_width"], 0.5)


class ParityGateToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = _load_parity_gate_module()

    def test_compare_frames_reports_numeric_metrics(self) -> None:
        import numpy as np

        render = np.full((4, 4, 4), 250, dtype=np.uint8)
        reference = np.full((4, 4, 4), 250, dtype=np.uint8)
        reference[2, 2, 0] = 100  # one differing pixel inside the text box

        metrics = self.gate.compare_frames(render, reference, text_boxes=((1.0, 1.0, 2.0, 2.0),))

        self.assertAlmostEqual(metrics["mae"], 150 / (4 * 4 * 3), places=4)
        self.assertAlmostEqual(metrics["mismatch_rate"], 1 / 16, places=4)
        self.assertAlmostEqual(metrics["mismatch_rate_text"], 1 / 4, places=4)
        self.assertAlmostEqual(metrics["mismatch_rate_non_text"], 0.0, places=4)
        self.assertEqual(metrics["max_abs_diff"], 150)

    def test_compare_frames_size_mismatch_raises(self) -> None:
        import numpy as np

        with self.assertRaises(ValueError):
            self.gate.compare_frames(np.zeros((4, 4, 4), dtype=np.uint8), np.zeros((5, 4, 4), dtype=np.uint8))

    def test_run_parity_gate_self_reference_is_zero_diff(self) -> None:
        import numpy as np

        document = parse_figma_document(_figma_frame_document())
        root = document.find_by_id("2388:41817")
        assert root is not None
        mapping = map_figma_frame_to_scene(root)
        reference = np.asarray(rasterize_scene_frame(mapping.frame))

        result = self.gate.run_parity_gate(_figma_frame_document(), "2388:41817", reference)

        self.assertEqual(result["metrics"]["max_abs_diff"], 0)
        self.assertAlmostEqual(result["metrics"]["mismatch_rate"], 0.0)
        self.assertEqual(result["scene_stats"]["texts"], 2)

    def test_run_parity_gate_detects_reference_drift(self) -> None:
        import numpy as np

        document = parse_figma_document(_figma_frame_document())
        root = document.find_by_id("2388:41817")
        assert root is not None
        mapping = map_figma_frame_to_scene(root)
        reference = np.asarray(rasterize_scene_frame(mapping.frame)).copy()
        reference[424:456, 810:1298, 0] = 0  # overwrite the welcome text region with pure red

        result = self.gate.run_parity_gate(_figma_frame_document(), "2388:41817", reference)

        self.assertGreater(result["metrics"]["mismatch_rate"], 0.0)
        self.assertGreater(result["metrics"]["mismatch_rate_text"], result["metrics"]["mismatch_rate_non_text"])

    def test_load_asset_rgba_reads_png_pixels(self) -> None:
        import tempfile

        import numpy as np
        from PIL import Image

        gate = self.gate
        with tempfile.TemporaryDirectory() as raw_dir:
            path = Path(raw_dir) / "icon.png"
            Image.new("RGBA", (4, 4), (10, 20, 30, 255)).save(path)

            rgba = gate.load_asset_rgba(path)

        self.assertEqual(rgba.shape, (4, 4, 4))
        self.assertEqual(rgba[0, 0].tolist(), [10, 20, 30, 255])

    def test_run_parity_gate_paints_assets_when_loader_provided(self) -> None:
        import tempfile

        import numpy as np

        gate = self.gate

        def loader(asset: str):
            array = np.zeros((4, 4, 4), dtype=np.uint8)
            array[..., 0] = 255
            array[..., 2] = 255
            array[..., 3] = 255
            return array

        document = {
            "name": "Icons",
            "document": {
                "id": "0:0",
                "name": "Document",
                "type": "DOCUMENT",
                "children": [
                    {
                        "id": "0:1",
                        "name": "Page",
                        "type": "CANVAS",
                        "background": [_solid("#ffffff")],
                        "children": [
                            {
                                "id": "1:1",
                                "name": "Panel",
                                "type": "FRAME",
                                "absoluteBoundingBox": {"x": 0, "y": 0, "width": 200, "height": 100},
                                "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                                "fills": [_solid("#ffffff")],
                                "children": [
                                    {
                                        "id": "1:2",
                                        "name": "icon",
                                        "type": "RECTANGLE",
                                        "absoluteBoundingBox": {"x": 10, "y": 10, "width": 16, "height": 16},
                                        "relativeTransform": [[1, 0, 10], [0, 1, 10]],
                                        "fills": [_solid("#ffffff")],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        }
        reference = np.full((100, 200, 4), 255, dtype=np.uint8)

        with_loader = gate.run_parity_gate(
            document,
            "1:1",
            reference,
            assets={"1:2": "assets/icons/dot.png"},
            asset_loader=loader,
        )
        without_loader = gate.run_parity_gate(
            document,
            "1:1",
            reference,
            assets={"1:2": "assets/icons/dot.png"},
        )

        self.assertGreater(with_loader["metrics"]["mismatch_rate"], 0.0)
        self.assertEqual(without_loader["metrics"]["mismatch_rate"], 0.0)

    def test_run_parity_gate_unknown_frame_raises(self) -> None:
        import numpy as np

        with self.assertRaises(ValueError):
            self.gate.run_parity_gate(_figma_frame_document(), "nope:1", np.zeros((1080, 1920, 4), dtype=np.uint8))


if __name__ == "__main__":
    unittest.main()

class SessionRowClampTests(unittest.TestCase):
    """Alec's Dec 13 correction: the declared box_width_px of a session
    title reaches INTO the row's timestamp column (title box 294.5 wide from
    x=18 → 312.5, timestamp '1m' at x=219), so a title clamped "within the
    box" still runs through its timestamp. The mapping must clamp the title
    to the effective box — before the same-row timestamp sibling — so the
    render lanes' box-clamp ellipsis truncates at the design's own point
    (the reference's titles end at ~207-210, before the 221+ timestamps)."""

    def _session_row_document(self) -> dict[str, object]:
        return {
            "name": "Session rows",
            "document": {
                "id": "0:0",
                "name": "Document",
                "type": "DOCUMENT",
                "children": [
                    {
                        "id": "1:1",
                        "name": "Canvas",
                        "type": "CANVAS",
                        "background": [_solid("#fafaf9")],
                        "children": [
                            {
                                "id": "1:2",
                                "name": "Past sessions",
                                "type": "FRAME",
                                "absoluteBoundingBox": {"x": 0, "y": 0, "width": 400, "height": 400},
                                "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                                "fills": [_solid("#fafaf9")],
                                "children": [
                                    {
                                        "id": "1:10",
                                        "name": "row",
                                        "type": "FRAME",
                                        "absoluteBoundingBox": {"x": 18, "y": 60, "width": 294.5, "height": 29},
                                        "relativeTransform": [[1, 0, 18], [0, 1, 60]],
                                        "fills": [],
                                        "children": [
                                            {
                                                "id": "1:11",
                                                "name": "Previous chat item",
                                                "type": "TEXT",
                                                "absoluteBoundingBox": {"x": 18, "y": 62, "width": 294.5250244140625, "height": 18},
                                                "relativeTransform": [[1, 0, 18], [0, 1, 62]],
                                                "characters": "Write a thesis statement for your agreement",
                                                "style": {
                                                    "fontFamily": "Switzer",
                                                    "fontWeight": 400,
                                                    "fontSize": 13,
                                                    "lineHeightPx": 18,
                                                    "letterSpacing": 0,
                                                    "textAlignHorizontal": "LEFT",
                                                    "textAlignVertical": "CENTER",
                                                    "textCase": "ORIGINAL",
                                                },
                                                "fills": [_solid("#262b27")],
                                            },
                                            {
                                                "id": "1:12",
                                                "name": "Session state",
                                                "type": "TEXT",
                                                "absoluteBoundingBox": {"x": 219, "y": 64, "width": 19, "height": 14},
                                                "relativeTransform": [[1, 0, 219], [0, 1, 64]],
                                                "characters": "1m",
                                                "style": {
                                                    "fontFamily": "Switzer",
                                                    "fontWeight": 400,
                                                    "fontSize": 11,
                                                    "lineHeightPx": 14,
                                                    "letterSpacing": 0,
                                                    "textAlignHorizontal": "RIGHT",
                                                    "textAlignVertical": "CENTER",
                                                    "textCase": "ORIGINAL",
                                                },
                                                "fills": [_solid("#878d84")],
                                            },
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        }

    def test_title_box_clamps_before_the_same_row_timestamp(self) -> None:
        document = parse_figma_document(self._session_row_document())
        root = document.find_by_id("1:2")
        assert root is not None
        mapping = map_figma_frame_to_scene(root)

        title = next(
            n for n in mapping.frame.nodes if isinstance(n, SceneTextNode) and "thesis" in n.text
        )
        # The effective box ends before the timestamp sibling at x=219 minus
        # the reference-calibrated 22px gap: 219 - 18 - 22 = 179, NOT the
        # declared 294.5 (the gap reproduces the reference's own truncation
        # point — title ink ends ~14px before the timestamp ink, with ~10px
        # of trailing-glyph/ellipsis ink overhang past the advance cut).
        self.assertEqual(title.box_width_px, 179.0)
        self.assertLess(title.x + title.box_width_px, 219.0, "the box never reaches the timestamp")

    def test_siblingless_row_inherits_the_component_clamp(self) -> None:
        """Session rows share one component: a row whose timestamp sibling
        did not survive the instance expansion (the 'Write a thesis...' row)
        inherits the effective clamp derived from its identical-geometry
        neighbors (same x, same declared box) — the design's uniform
        truncation point."""
        document = parse_figma_document(self._session_row_document())
        root = document.find_by_id("1:2")
        assert root is not None
        # Add the siblingless row: same x/box, different y, no timestamp.
        from dataclasses import replace as _replace

        from luvatrix_core.core.figma_document import Box, Transform

        frame = document.find_by_id("1:2")
        row = next(c for c in frame.children if c.id == "1:10")
        text = next(c for c in row.children if c.id == "1:11")
        lonely_row = _replace(
            row,
            id="1:20",
            name="row (no timestamp)",
            box=Box(x=18, y=100, width=294.5, height=29),
            children=(),
        )
        lonely_text = _replace(
            text,
            id="1:21",
            box=Box(x=18, y=102, width=294.5250244140625, height=18),
            absolute_transform=Transform.identity().compose(
                Transform(1.0, 0.0, 18.0, 0.0, 1.0, 102.0)
            ),
            characters="Write a thesis statement for your agreement (no timestamp row)",
        )
        root_with_lonely_row = _replace(
            frame, children=tuple(frame.children) + (_replace(lonely_row, children=(lonely_text,)),)
        )

        mapping = map_figma_frame_to_scene(root_with_lonely_row)
        lonely_title = next(
            n
            for n in mapping.frame.nodes
            if isinstance(n, SceneTextNode) and "no timestamp row" in n.text
        )
        self.assertEqual(
            lonely_title.box_width_px, 179.0,
            "the siblingless row inherits the component's effective clamp",
        )

    def test_timestamp_sibling_keeps_its_own_box(self) -> None:
        document = parse_figma_document(self._session_row_document())
        root = document.find_by_id("1:2")
        assert root is not None
        mapping = map_figma_frame_to_scene(root)

        stamp = next(
            n for n in mapping.frame.nodes if isinstance(n, SceneTextNode) and n.text == "1m"
        )
        self.assertEqual(stamp.box_width_px, 19.0, "the small sibling's own box is untouched")
