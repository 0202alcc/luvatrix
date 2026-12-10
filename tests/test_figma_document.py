"""Typed parse and validation tests for the Figma REST document model.

Fixtures are hand-derived from the frozen Nomic Platform v3 design
snapshots: the Assistant page node dump (desktop 1920x1080 "Main page"
frame 2388:41817, mobile 390x844 frame 6492:42089, 375x812 legacy
frames, sections, slots, hidden nodes), the local component metadata
(task/artifact component sets with State/Type variant names), and the
variable token sheet (solid 8-digit alpha hex colors, composite
Font(...) typography tokens, single and multi-layer DROP_SHADOW
effects, corner radii).
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_document import (
    BlurEffect,
    CanvasNode,
    ComponentNode,
    ComponentSetNode,
    DocumentNode,
    FigmaDocumentError,
    FrameNode,
    InstanceNode,
    NodeKind,
    SectionNode,
    SlotNode,
    TextNode,
    VectorNode,
    parse_figma_document,
)


def _rgba_from_hex(hex_color: str) -> dict[str, float]:
    value = hex_color.lstrip("#")
    if len(value) == 8:
        alpha = int(value[6:8], 16) / 255.0
    else:
        alpha = 1.0
    return {
        "r": int(value[0:2], 16) / 255.0,
        "g": int(value[2:4], 16) / 255.0,
        "b": int(value[4:6], 16) / 255.0,
        "a": alpha,
    }


def _solid(hex_color: str) -> dict[str, object]:
    return {
        "type": "SOLID",
        "visible": True,
        "opacity": 1.0,
        "color": _rgba_from_hex(hex_color),
    }


def _drop_shadow(offset_x: float, offset_y: float, radius: float, spread: float) -> dict[str, object]:
    return {
        "type": "DROP_SHADOW",
        "visible": True,
        "color": _rgba_from_hex("#0000000D"),
        "offset": {"x": offset_x, "y": offset_y},
        "radius": radius,
        "spread": spread,
    }


def _frame(
    node_id: str,
    name: str,
    x: float,
    y: float,
    width: float,
    height: float,
    rel: tuple[float, float] | None = None,
    **extra: object,
) -> dict[str, object]:
    offset_x, offset_y = rel if rel is not None else (x, y)
    node: dict[str, object] = {
        "id": node_id,
        "name": name,
        "type": "FRAME",
        "absoluteBoundingBox": {"x": x, "y": y, "width": width, "height": height},
        "relativeTransform": [[1, 0, offset_x], [0, 1, offset_y]],
    }
    node.update(extra)
    return node


def _gradient_fill() -> dict[str, object]:
    return {
        "type": "GRADIENT_LINEAR",
        "visible": True,
        "gradientHandlePositions": [
            {"x": 0.0, "y": 0.0},
            {"x": 1.0, "y": 0.0},
            {"x": 0.0, "y": 1.0},
        ],
        "gradientStops": [
            {"position": 0.0, "color": _rgba_from_hex("#fafaf9")},
            {"position": 1.0, "color": _rgba_from_hex("#bec0bf")},
        ],
    }


def _placeholder_text() -> dict[str, object]:
    return {
        "id": "I2388:41825;10821:11800",
        "name": "Ask anything",
        "type": "TEXT",
        "absoluteBoundingBox": {"x": -5984.75, "y": -7953, "width": 400, "height": 20},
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


def _ai_form_container() -> dict[str, object]:
    return {
        "id": "2388:41825",
        "name": "AI form container",
        "type": "INSTANCE",
        "componentId": "10821:11791",
        "absoluteBoundingBox": {"x": -5992.75, "y": -7965, "width": 596, "height": 92},
        "relativeTransform": [[1, 0, 0], [0, 1, 64]],
        "fills": [_solid("#ffffff")],
        "cornerRadius": 8,
        "effects": [
            _drop_shadow(0, 4, 6, -4),
            _drop_shadow(0, 10, 15, -3),
        ],
        "children": [_placeholder_text()],
    }


def _content_div() -> dict[str, object]:
    return {
        "id": "2388:41821",
        "name": "div",
        "type": "FRAME",
        "absoluteBoundingBox": {"x": -6526.75, "y": -8401, "width": 1664, "height": 964},
        "relativeTransform": [[1, 0, 0], [0, 1, 52]],
        "children": [
            {
                "id": "2388:41822",
                "name": "conainer",
                "type": "FRAME",
                "absoluteBoundingBox": {"x": -6506.75, "y": -8029, "width": 1624, "height": 156},
                "relativeTransform": [[1, 0, 20], [0, 1, 372]],
                "children": [
                    {
                        "id": "2388:41823",
                        "name": "container",
                        "type": "FRAME",
                        "absoluteBoundingBox": {"x": -5992.75, "y": -8029, "width": 596, "height": 156},
                        "relativeTransform": [[1, 0, 514], [0, 1, 0]],
                        "children": [
                            {
                                "id": "2388:41824",
                                "name": "Welcome fellow, nice to see you. What’s new?",
                                "type": "TEXT",
                                "absoluteBoundingBox": {"x": -5938.75, "y": -8029, "width": 488, "height": 32},
                                "relativeTransform": [[1, 0, 54], [0, 1, 0]],
                                "characters": "Welcome fellow, nice to see you. What’s new?",
                                "style": {
                                    "fontFamily": "Switzer",
                                    "fontPostScriptName": "Switzer-Semibold",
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
                            _ai_form_container(),
                        ],
                    },
                    {
                        "id": "2388:42100",
                        "name": "badge",
                        "type": "RECTANGLE",
                        "absoluteBoundingBox": {"x": -6444.75, "y": -8029, "width": 62, "height": 24},
                        "relativeTransform": [[0, -1, 62], [1, 0, 0]],
                        "fills": [_solid("#ca8a04")],
                        "cornerRadius": 0,
                        "rectangleCornerRadii": [12, 12, 0, 0],
                        "effects": [_drop_shadow(0, 1, 3, 0)],
                    },
                ],
            }
        ],
    }


def _header_instance() -> dict[str, object]:
    return {
        "id": "6387:10127",
        "name": "Header",
        "type": "INSTANCE",
        "componentId": "6387:10120",
        "absoluteBoundingBox": {"x": -6526.75, "y": -8453, "width": 1664, "height": 52},
        "relativeTransform": [[1, 0, 0], [0, 1, 0]],
        "fills": [_solid("#ffffff")],
        "children": [
            {
                "id": "I6387:10127;10821:10671",
                "name": "Tree",
                "type": "SLOT",
                "absoluteBoundingBox": {"x": -6506.75, "y": -8443, "width": 111, "height": 32},
                "relativeTransform": [[1, 0, 20], [0, 1, 10]],
                "children": [
                    {
                        "id": "I6387:10127;10821:11764",
                        "name": "_Project selection",
                        "type": "INSTANCE",
                        "componentId": "6387:10110",
                        "absoluteBoundingBox": {"x": -6506.75, "y": -8443, "width": 111, "height": 32},
                        "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                        "fills": [],
                        "children": [],
                    },
                ],
            },
            {
                "id": "I6387:10127;10821:10673",
                "name": "/",
                "type": "TEXT",
                "visible": False,
                "absoluteBoundingBox": {"x": -6389.75, "y": -8441, "width": 7, "height": 28},
                "relativeTransform": [[1, 0, 137], [0, 1, 12]],
                "characters": "/",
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
                "fills": [_solid("#262b27")],
            },
        ],
    }


def _sidebar_instance() -> dict[str, object]:
    return {
        "id": "6387:10178",
        "name": "Sidebar",
        "type": "INSTANCE",
        "componentId": "6387:10162",
        "absoluteBoundingBox": {"x": -6782.75, "y": -8453, "width": 256, "height": 1080},
        "relativeTransform": [[1, 0, 0], [0, 1, 0]],
        "fills": [_solid("#ffffff")],
        "strokes": [_solid("#bec0bf")],
        "strokeWeight": 0.5,
        "strokeAlign": "INSIDE",
        "children": [],
    }


def _main_page_section() -> dict[str, object]:
    return {
        "id": "2388:41816",
        "name": "Assistant Main page",
        "type": "SECTION",
        "absoluteBoundingBox": {"x": -7462.75, "y": -8666, "width": 2680, "height": 8238},
        "relativeTransform": [[1, 0, -7462.75], [0, 1, -8666]],
        "children": [
            _frame(
                "2388:41817",
                "Main page",
                -6782.75,
                -8453,
                1920,
                1080,
                rel=(680, 213),
                fills=[_solid("#fafaf9")],
                children=[
                    _sidebar_instance(),
                    {
                        "id": "2388:41819",
                        "name": "First",
                        "type": "FRAME",
                        "absoluteBoundingBox": {"x": -6526.75, "y": -8453, "width": 1664, "height": 1080},
                        "relativeTransform": [[1, 0, 256], [0, 1, 0]],
                        "children": [
                            _header_instance(),
                            _content_div(),
                            {
                                "id": "2388:41899",
                                "name": "line",
                                "type": "VECTOR",
                                "visible": False,
                                "absoluteBoundingBox": {"x": -6325.75, "y": -8447, "width": 0, "height": 20},
                                "relativeTransform": [[1, 0, 201], [0, 1, 6]],
                                "fills": [_solid("#bec0bf")],
                            },
                            {
                                "id": "2388:42121",
                                "name": "dot",
                                "type": "ELLIPSE",
                                "absoluteBoundingBox": {"x": -5626.75, "y": -8444, "width": 2, "height": 2},
                                "relativeTransform": [[1, 0, 900], [0, 1, 9]],
                                "fills": [_solid("#48816d")],
                            },
                        ],
                    },
                ],
            )
        ],
    }


def _mobile_section() -> dict[str, object]:
    return {
        "id": "6492:40425",
        "name": "Mobile",
        "type": "SECTION",
        "absoluteBoundingBox": {"x": -12287.5, "y": -8767, "width": 3169, "height": 1542},
        "relativeTransform": [[1, 0, -12287.5], [0, 1, -8767]],
        "children": [
            _frame("6492:42089", "Main page", -12177.5, -8530, 390, 844, rel=(110, 237), fills=[_solid("#fafaf9")]),
            _frame("6492:40426", "Assistant main page/Cards view", -12208.0, -8687, 375, 812, rel=(79.5, 80), fills=[_solid("#fafaf9")]),
        ],
    }


def _assistant_document() -> dict[str, object]:
    return {
        "name": "Nomic Platform v3",
        "schemaVersion": 0,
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
                        _main_page_section(),
                        _mobile_section(),
                        _frame(
                            "6492:40259",
                            "Actions with chat (v2)",
                            -8979.5,
                            -8687,
                            375,
                            812,
                            fills=[_gradient_fill()],
                            effects=[{"type": "LAYER_BLUR", "visible": True, "radius": 4}],
                        ),
                    ],
                }
            ],
        },
        "components": {
            "6387:10162": {"key": "c-sidebar", "name": "Sidebar", "description": "", "componentSetId": "6387:10161"},
            "6387:10120": {"key": "c-header", "name": "Header", "description": "", "componentSetId": "6387:10119"},
            "6387:10110": {
                "key": "c-project-selection",
                "name": "_Project selection",
                "description": "",
                "componentSetId": "6387:10109",
            },
            "10821:11791": {
                "key": "c-ai-form",
                "name": "AI form container",
                "description": "",
                "componentSetId": "10821:11790",
            },
        },
        "componentSets": {
            "6387:10161": {"key": "s-sidebar", "name": "Sidebar"},
            "6387:10119": {"key": "s-header", "name": "Header"},
            "6387:10109": {"key": "s-project-selection", "name": "_Project selection"},
            "10821:11790": {"key": "s-ai-form", "name": "AI form container"},
        },
    }


def _variant_component(node_id: str, name: str, x: float, y: float) -> dict[str, object]:
    return {
        "id": node_id,
        "name": name,
        "type": "COMPONENT",
        "absoluteBoundingBox": {"x": x, "y": y, "width": 662, "height": 56},
        "relativeTransform": [[1, 0, x], [0, 1, y]],
        "fills": [_solid("#ffffff")],
        "cornerRadius": 8,
        "children": [],
    }


def _local_components_document() -> dict[str, object]:
    return {
        "name": "Nomic Platform v3",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "2:36926",
                    "name": "Local components",
                    "type": "CANVAS",
                    "background": [_solid("#ffffff")],
                    "children": [
                        {
                            "id": "2:35786",
                            "name": "task",
                            "type": "COMPONENT_SET",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 694, "height": 248},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "children": [
                                _variant_component("2:35787", "State=Default", 16, 16),
                                _variant_component("2:35793", "State=Hover", 16, 96),
                                _variant_component("2:35799", "State=Click", 16, 176),
                            ],
                        },
                        {
                            "id": "15:44701",
                            "name": "Artifact",
                            "type": "COMPONENT_SET",
                            "absoluteBoundingBox": {"x": 733, "y": 0, "width": 726, "height": 232},
                            "relativeTransform": [[1, 0, 733], [0, 1, 0]],
                            "children": [
                                _variant_component("15:44702", "Type=Document, State=Default", 16, 16),
                                _variant_component("15:44720", "Type=Drawing, State=Default", 16, 88),
                            ],
                        },
                    ],
                }
            ],
        },
        "components": {
            "2:35787": {"key": "k-1", "name": "task", "description": "", "componentSetId": "2:35786"},
            "2:35793": {"key": "k-2", "name": "task", "description": "", "componentSetId": "2:35786"},
            "2:35799": {"key": "k-3", "name": "task", "description": "", "componentSetId": "2:35786"},
            "15:44702": {"key": "k-4", "name": "Artifact", "description": "", "componentSetId": "15:44701"},
            "15:44720": {"key": "k-5", "name": "Artifact", "description": "", "componentSetId": "15:44701"},
        },
        "componentSets": {
            "2:35786": {"key": "s-task", "name": "task"},
            "15:44701": {"key": "s-artifact", "name": "Artifact"},
        },
    }


class FigmaDocumentParseTests(unittest.TestCase):
    def test_parse_builds_typed_node_tree(self) -> None:
        document = parse_figma_document(_assistant_document())

        root = document.root
        self.assertIsInstance(root, DocumentNode)
        self.assertEqual(root.kind, NodeKind.DOCUMENT)
        canvas = root.children[0]
        self.assertIsInstance(canvas, CanvasNode)
        self.assertEqual(canvas.kind, NodeKind.CANVAS)
        self.assertEqual(canvas.name, "- Assistant")
        section = canvas.children[0]
        self.assertIsInstance(section, SectionNode)
        self.assertEqual(section.name, "Assistant Main page")
        frame = section.children[0]
        self.assertIsInstance(frame, FrameNode)
        self.assertEqual(frame.name, "Main page")

    def test_parse_maps_every_design_node_kind(self) -> None:
        document = parse_figma_document(_assistant_document())

        self.assertIsInstance(document.root.find_by_id("2388:41817"), FrameNode)
        sidebar = document.root.find_by_id("6387:10178")
        self.assertIsInstance(sidebar, InstanceNode)
        self.assertEqual(sidebar.kind, NodeKind.INSTANCE)
        self.assertIsInstance(document.root.find_by_id("I6387:10127;10821:10671"), SlotNode)
        welcome = document.root.find_by_id("2388:41824")
        self.assertIsInstance(welcome, TextNode)
        self.assertEqual(welcome.characters, "Welcome fellow, nice to see you. What’s new?")
        line = document.root.find_by_id("2388:41899")
        self.assertIsInstance(line, VectorNode)
        self.assertEqual(line.kind, NodeKind.VECTOR)
        dot = document.root.find_by_id("2388:42121")
        self.assertIsInstance(dot, VectorNode)
        self.assertEqual(dot.kind, NodeKind.ELLIPSE)
        badge = document.root.find_by_id("2388:42100")
        self.assertIsInstance(badge, VectorNode)
        self.assertEqual(badge.kind, NodeKind.RECTANGLE)

    def test_canvas_background_becomes_canvas_fills(self) -> None:
        document = parse_figma_document(_assistant_document())

        canvas = document.canvases()[0]
        self.assertEqual(canvas.name, "- Assistant")
        self.assertEqual(len(canvas.background), 1)
        self.assertEqual(canvas.background[0].hex_color, "#FAFAF9")

    def test_absolute_bounding_boxes_are_preserved(self) -> None:
        document = parse_figma_document(_assistant_document())

        frame = document.root.find_by_id("2388:41817")
        assert frame is not None and frame.box is not None
        self.assertEqual(
            (frame.box.x, frame.box.y, frame.box.width, frame.box.height),
            (-6782.75, -8453.0, 1920.0, 1080.0),
        )
        mobile = document.root.find_by_id("6492:42089")
        assert mobile is not None and mobile.box is not None
        self.assertEqual(
            (mobile.box.x, mobile.box.y, mobile.box.width, mobile.box.height),
            (-12177.5, -8530.0, 390.0, 844.0),
        )

    def test_absolute_transforms_compose_nested_relative_transforms(self) -> None:
        document = parse_figma_document(_assistant_document())

        self.assertEqual(document.root.absolute_transform.translation(), (0.0, 0.0))
        welcome = document.root.find_by_id("2388:41824")
        assert welcome is not None
        self.assertEqual(welcome.absolute_transform.translation(), (-5938.75, -8029.0))

    def test_absolute_transforms_compose_linear_parts(self) -> None:
        document = parse_figma_document(_assistant_document())

        badge = document.root.find_by_id("2388:42100")
        assert badge is not None
        transform = badge.absolute_transform
        self.assertEqual(transform.translation(), (-6444.75, -8029.0))
        self.assertEqual((transform.a, transform.b, transform.c, transform.d), (0.0, -1.0, 1.0, 0.0))

    def test_hidden_nodes_parse_with_visible_false(self) -> None:
        document = parse_figma_document(_assistant_document())

        slash = document.root.find_by_id("I6387:10127;10821:10673")
        assert slash is not None
        self.assertFalse(slash.visible)
        self.assertTrue(slash.is_hidden)
        frame = document.root.find_by_id("2388:41817")
        assert frame is not None
        self.assertTrue(frame.visible)
        self.assertFalse(frame.is_hidden)

    def test_unsupported_paints_and_effects_collect_warnings(self) -> None:
        document = parse_figma_document(_assistant_document())

        legacy = document.root.find_by_id("6492:40259")
        assert legacy is not None
        self.assertIsInstance(legacy, FrameNode)
        self.assertEqual(legacy.fills, ())
        self.assertEqual(legacy.effects, ())
        # Gradient paints stay unsupported and warned; LAYER_BLUR is now a
        # parsed doc-model extension (NATIVE-05) so it no longer warns —
        # the blur bakes through the native compiler path instead.
        self.assertEqual(len(document.warnings), 1)
        self.assertTrue(any("GRADIENT_LINEAR" in warning for warning in document.warnings))
        self.assertFalse(any("LAYER_BLUR" in warning for warning in document.warnings))
        self.assertEqual(legacy.blur_effects, (BlurEffect(radius=4.0, visible=True),))

    def test_background_blur_still_skipped_with_warning(self) -> None:
        """BACKGROUND_BLUR stays out of scope: it blurs whatever is behind
        the layer, which no bake can reproduce honestly, so it keeps the
        unsupported-effect warning instead of parsing into blur_effects."""
        document = parse_figma_document(
            {
                "name": "bg-blur probe",
                "schemaVersion": 0,
                "document": {
                    "id": "0:0",
                    "name": "Document",
                    "type": "DOCUMENT",
                    "children": [
                        {
                            "id": "0:1",
                            "name": "Page",
                            "type": "CANVAS",
                            "background": [],
                            "children": [
                                _frame(
                                    "1:1",
                                    "blurred",
                                    0,
                                    0,
                                    100,
                                    50,
                                    fills=[_solid("#ffffff")],
                                    effects=[
                                        {"type": "BACKGROUND_BLUR", "visible": True, "radius": 8},
                                        {"type": "LAYER_BLUR", "visible": True, "radius": 5},
                                    ],
                                )
                            ],
                        }
                    ],
                },
            }
        )

        frame = document.root.find_by_id("1:1")
        assert frame is not None
        self.assertEqual(frame.blur_effects, (BlurEffect(radius=5.0, visible=True),))
        self.assertTrue(any("BACKGROUND_BLUR" in warning for warning in document.warnings))
        self.assertFalse(any("LAYER_BLUR" in warning for warning in document.warnings))

    def test_layer_blur_validates_radius_and_visibility(self) -> None:
        with self.assertRaises(FigmaDocumentError):
            parse_figma_document(
                {
                    "name": "bad radius",
                    "schemaVersion": 0,
                    "document": {
                        "id": "0:0",
                        "name": "Document",
                        "type": "DOCUMENT",
                        "children": [
                            {
                                "id": "0:1",
                                "name": "Page",
                                "type": "CANVAS",
                                "background": [],
                                "children": [
                                    _frame(
                                        "1:1",
                                        "blurred",
                                        0,
                                        0,
                                        10,
                                        10,
                                        fills=[],
                                        effects=[{"type": "LAYER_BLUR", "visible": True, "radius": -2}],
                                    )
                                ],
                            }
                        ],
                    },
                }
            )
        with self.assertRaises(FigmaDocumentError):
            parse_figma_document(
                {
                    "name": "bad visible",
                    "schemaVersion": 0,
                    "document": {
                        "id": "0:0",
                        "name": "Document",
                        "type": "DOCUMENT",
                        "children": [
                            {
                                "id": "0:1",
                                "name": "Page",
                                "type": "CANVAS",
                                "background": [],
                                "children": [
                                    _frame(
                                        "1:1",
                                        "blurred",
                                        0,
                                        0,
                                        10,
                                        10,
                                        fills=[],
                                        effects=[{"type": "LAYER_BLUR", "visible": "yes", "radius": 2}],
                                    )
                                ],
                            }
                        ],
                    },
                }
            )


class FigmaPaintStyleTests(unittest.TestCase):
    def test_solid_fill_hex_color_round_trips_token_values(self) -> None:
        document = parse_figma_document(_assistant_document())

        placeholder = document.root.find_by_id("I2388:41825;10821:11800")
        assert placeholder is not None
        fill = placeholder.fills[0]
        self.assertAlmostEqual(fill.effective_alpha, 0.6)
        self.assertEqual(fill.hex_color, "#2E343099")

        welcome = document.root.find_by_id("2388:41824")
        assert welcome is not None
        self.assertEqual(welcome.fills[0].hex_color, "#262B27")

    def test_strokes_parse_with_weight_and_align(self) -> None:
        document = parse_figma_document(_assistant_document())

        sidebar = document.root.find_by_id("6387:10178")
        assert sidebar is not None
        self.assertEqual(len(sidebar.strokes), 1)
        self.assertEqual(sidebar.strokes[0].hex_color, "#BEC0BF")
        self.assertEqual(sidebar.stroke_weight, 0.5)
        self.assertEqual(sidebar.stroke_align, "INSIDE")

    def test_uniform_corner_radius(self) -> None:
        document = parse_figma_document(_assistant_document())

        form = document.root.find_by_id("2388:41825")
        assert form is not None
        assert form.corner_radii is not None
        self.assertEqual(
            (
                form.corner_radii.top_left,
                form.corner_radii.top_right,
                form.corner_radii.bottom_left,
                form.corner_radii.bottom_right,
            ),
            (8.0, 8.0, 8.0, 8.0),
        )
        self.assertTrue(form.corner_radii.is_uniform)

    def test_per_corner_radii_win_over_uniform_radius(self) -> None:
        document = parse_figma_document(_assistant_document())

        badge = document.root.find_by_id("2388:42100")
        assert badge is not None
        assert badge.corner_radii is not None
        self.assertEqual(
            (
                badge.corner_radii.top_left,
                badge.corner_radii.top_right,
                badge.corner_radii.bottom_left,
                badge.corner_radii.bottom_right,
            ),
            (12.0, 12.0, 0.0, 0.0),
        )
        self.assertFalse(badge.corner_radii.is_uniform)

    def test_multi_layer_drop_shadows_parse(self) -> None:
        document = parse_figma_document(_assistant_document())

        form = document.root.find_by_id("2388:41825")
        assert form is not None
        self.assertEqual(len(form.effects), 2)
        first, second = form.effects
        self.assertEqual(first.kind, "DROP_SHADOW")
        self.assertEqual(
            (first.offset_x, first.offset_y, first.radius, first.spread), (0.0, 4.0, 6.0, -4.0)
        )
        self.assertAlmostEqual(first.color.a, 13 / 255)
        self.assertEqual(first.hex_color, "#0000000D")
        self.assertEqual(
            (second.offset_x, second.offset_y, second.radius, second.spread), (0.0, 10.0, 15.0, -3.0)
        )

    def test_single_layer_drop_shadow_parse(self) -> None:
        document = parse_figma_document(_assistant_document())

        badge = document.root.find_by_id("2388:42100")
        assert badge is not None
        self.assertEqual(len(badge.effects), 1)
        shadow = badge.effects[0]
        self.assertEqual(
            (shadow.offset_x, shadow.offset_y, shadow.radius, shadow.spread), (0.0, 1.0, 3.0, 0.0)
        )


class FigmaTypographyTests(unittest.TestCase):
    def test_heading_typography_parses(self) -> None:
        document = parse_figma_document(_assistant_document())

        welcome = document.root.find_by_id("2388:41824")
        assert welcome is not None and welcome.typography is not None
        typography = welcome.typography
        self.assertEqual(typography.family, "Switzer")
        self.assertEqual(typography.post_script_name, "Switzer-Semibold")
        self.assertEqual(typography.size, 24.0)
        self.assertEqual(typography.weight, 600)
        self.assertEqual(typography.line_height_px, 32.0)
        self.assertIsNone(typography.line_height_percent)
        self.assertEqual(typography.letter_spacing, -2.0)
        self.assertEqual(typography.align_horizontal, "CENTER")
        self.assertEqual(typography.align_vertical, "CENTER")

    def test_text_auto_resize_parses(self) -> None:
        document = parse_figma_document(_assistant_document())
        welcome = document.root.find_by_id("2388:41824")
        assert welcome is not None and welcome.typography is not None
        self.assertEqual(welcome.typography.text_auto_resize, "NONE")

    def test_text_auto_resize_validated(self) -> None:
        data = _assistant_document()
        text_node = (
            data["document"]["children"][0]["children"][0]["children"][0]["children"][1]
            ["children"][1]["children"][0]["children"][0]["children"][0]
        )
        assert isinstance(text_node, dict)
        text_node["style"]["textAutoResize"] = "SIDEWAYS"
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("textAutoResize", str(raised.exception))

    def test_small_typography_parses(self) -> None:
        document = parse_figma_document(_assistant_document())

        placeholder = document.root.find_by_id("I2388:41825;10821:11800")
        assert placeholder is not None and placeholder.typography is not None
        typography = placeholder.typography
        self.assertEqual(
            (typography.size, typography.weight, typography.line_height_px, typography.letter_spacing),
            (12.0, 500, 20.0, 0.0),
        )
        self.assertEqual(typography.align_horizontal, "LEFT")


class FigmaComponentTests(unittest.TestCase):
    def test_instance_component_id_resolves_to_component_ref(self) -> None:
        document = parse_figma_document(_assistant_document())

        sidebar = document.root.find_by_id("6387:10178")
        assert sidebar is not None
        self.assertEqual(sidebar.component_id, "6387:10162")
        ref = document.components["6387:10162"]
        self.assertEqual(ref.name, "Sidebar")
        self.assertEqual(ref.component_set_id, "6387:10161")
        set_ref = document.component_sets.get("6387:10161")
        assert set_ref is not None
        self.assertEqual(set_ref.name, "Sidebar")

    def test_component_set_children_are_components(self) -> None:
        document = parse_figma_document(_local_components_document())

        task_set = document.root.find_by_id("2:35786")
        self.assertIsInstance(task_set, ComponentSetNode)
        assert task_set is not None
        self.assertEqual([child.name for child in task_set.children], ["State=Default", "State=Hover", "State=Click"])
        self.assertTrue(all(isinstance(child, ComponentNode) for child in task_set.children))
        self.assertEqual(document.components["2:35793"].component_set_id, "2:35786")

    def test_component_variant_properties_decode_from_name(self) -> None:
        document = parse_figma_document(_local_components_document())

        variant = document.root.find_by_id("15:44702")
        assert variant is not None
        self.assertEqual(variant.name, "Type=Document, State=Default")
        self.assertEqual(variant.variant_properties, {"Type": "Document", "State": "Default"})

    def test_legacy_symbol_type_aliases_component(self) -> None:
        data = _local_components_document()
        canvas = data["document"]["children"][0]
        assert isinstance(canvas, dict)
        canvas["children"].append(
            {
                "id": "2:99999",
                "name": "State=Default",
                "type": "SYMBOL",
                "absoluteBoundingBox": {"x": 1600, "y": 0, "width": 200, "height": 68},
                "relativeTransform": [[1, 0, 1600], [0, 1, 0]],
                "fills": [_solid("#ffffff")],
                "children": [],
            }
        )

        document = parse_figma_document(data)
        node = document.root.find_by_id("2:99999")
        self.assertIsInstance(node, ComponentNode)
        assert node is not None
        self.assertEqual(node.kind, NodeKind.COMPONENT)


class FigmaTraversalTests(unittest.TestCase):
    def test_walk_visits_preorder(self) -> None:
        document = parse_figma_document(_assistant_document())

        canvas = document.canvases()[0]
        names = [node.name for node in canvas.walk()]
        self.assertEqual(names[0], "- Assistant")
        self.assertEqual(names[1], "Assistant Main page")
        self.assertEqual(names[2], "Main page")
        self.assertIn("Tree", names)
        self.assertIn("AI form container", names)

    def test_find_by_id(self) -> None:
        document = parse_figma_document(_assistant_document())

        found = document.find_by_id("2388:41817")
        assert found is not None
        self.assertEqual(found.name, "Main page")
        self.assertIsNone(document.find_by_id("missing:1"))

    def test_find_by_name_first_and_all(self) -> None:
        document = parse_figma_document(_assistant_document())

        first = document.find_by_name("Main page")
        assert first is not None
        self.assertEqual(first.id, "2388:41817")
        mains = document.find_all_by_name("Main page")
        self.assertEqual(len(mains), 2)
        self.assertEqual(
            {(main.box.width, main.box.height) for main in mains if main.box is not None},
            {(1920.0, 1080.0), (390.0, 844.0)},
        )

    def test_resolve_canvases_sections_and_frames(self) -> None:
        document = parse_figma_document(_assistant_document())

        self.assertEqual([canvas.name for canvas in document.canvases()], ["- Assistant"])
        self.assertEqual(
            [section.name for section in document.sections()],
            ["Assistant Main page", "Mobile"],
        )
        main_section = document.find_by_name("Assistant Main page")
        assert main_section is not None
        frames = main_section.child_frames()
        self.assertEqual([frame.id for frame in frames], ["2388:41817"])
        mobile_section = document.find_by_name("Mobile")
        assert mobile_section is not None
        self.assertEqual([frame.name for frame in mobile_section.child_frames()], ["Main page", "Assistant main page/Cards view"])

    def test_descendant_frames_include_nested(self) -> None:
        document = parse_figma_document(_assistant_document())

        first = document.find_by_id("2388:41819")
        assert first is not None
        ids = [frame.id for frame in first.descendant_frames()]
        self.assertIn("2388:41821", ids)
        self.assertIn("2388:41823", ids)


class FigmaValidationTests(unittest.TestCase):
    def test_missing_document_key_raises(self) -> None:
        with self.assertRaises(FigmaDocumentError):
            parse_figma_document({"name": "no root"})

    def test_non_object_document_raises(self) -> None:
        with self.assertRaises(FigmaDocumentError):
            parse_figma_document(["not", "an", "object"])

    def test_root_must_be_document_type(self) -> None:
        data = _assistant_document()
        data["document"]["type"] = "CANVAS"
        with self.assertRaises(FigmaDocumentError):
            parse_figma_document(data)

    def test_unknown_node_type_raises_with_path(self) -> None:
        data = _assistant_document()
        canvas = data["document"]["children"][0]
        assert isinstance(canvas, dict)
        canvas["children"].append(
            {
                "id": "9:9",
                "name": "Sticky",
                "type": "STICKY",
                "children": [],
            }
        )
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("STICKY", str(raised.exception))
        self.assertIn("children[3]", str(raised.exception))

    def test_duplicate_node_ids_raise(self) -> None:
        data = _assistant_document()
        canvas = data["document"]["children"][0]
        assert isinstance(canvas, dict)
        canvas["children"].append(_frame("2388:41817", "Duplicate", 0, 0, 10, 10))
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("duplicate", str(raised.exception).lower())

    def test_text_node_requires_characters(self) -> None:
        data = _assistant_document()
        text_node = (
            data["document"]["children"][0]["children"][0]["children"][0]["children"][1]
            ["children"][1]["children"][0]["children"][0]["children"][0]
        )
        assert isinstance(text_node, dict)
        del text_node["characters"]
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("characters", str(raised.exception))

    def test_instance_node_requires_component_id(self) -> None:
        data = _assistant_document()
        sidebar = data["document"]["children"][0]["children"][0]["children"][0]["children"][0]
        assert isinstance(sidebar, dict)
        del sidebar["componentId"]
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("componentId", str(raised.exception))

    def test_malformed_relative_transform_raises(self) -> None:
        data = _assistant_document()
        frame = data["document"]["children"][0]["children"][0]["children"][0]
        assert isinstance(frame, dict)
        frame["relativeTransform"] = [[1, 0], [0, 1]]
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("relativeTransform", str(raised.exception))

    def test_negative_box_width_raises(self) -> None:
        data = _assistant_document()
        frame = data["document"]["children"][0]["children"][0]["children"][0]
        assert isinstance(frame, dict)
        frame["absoluteBoundingBox"] = {"x": 0, "y": 0, "width": -10, "height": 100}
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("width", str(raised.exception))

    def test_out_of_range_color_channel_raises(self) -> None:
        data = _assistant_document()
        frame = data["document"]["children"][0]["children"][0]["children"][0]
        assert isinstance(frame, dict)
        frame["fills"] = [{"type": "SOLID", "color": {"r": 1.5, "g": 0.0, "b": 0.0, "a": 1.0}}]
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("color", str(raised.exception))

    def test_invalid_text_align_raises(self) -> None:
        data = _assistant_document()
        text_node = (
            data["document"]["children"][0]["children"][0]["children"][0]["children"][1]
            ["children"][1]["children"][0]["children"][0]["children"][0]
        )
        assert isinstance(text_node, dict)
        text_node["style"]["textAlignHorizontal"] = "DIAGONAL"
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("textAlignHorizontal", str(raised.exception))

    def test_document_children_must_be_canvases(self) -> None:
        data = _assistant_document()
        data["document"]["children"].append(_frame("9:1", "Stray", 0, 0, 10, 10))
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("CANVAS", str(raised.exception))

    def test_component_set_children_must_be_components(self) -> None:
        data = _local_components_document()
        component_set = data["document"]["children"][0]["children"][0]
        assert isinstance(component_set, dict)
        component_set["children"].append(_frame("9:2", "Stray", 0, 0, 10, 10))
        with self.assertRaises(FigmaDocumentError) as raised:
            parse_figma_document(data)
        self.assertIn("COMPONENT", str(raised.exception))


if __name__ == "__main__":
    unittest.main()