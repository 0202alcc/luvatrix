"""Figma prototype interaction tests (figma-8).

Fixtures derive from the real Assistant page prototype data: sidebar
items with ON_HOVER CHANGE_TO variant swaps (destinationId = the hover
component), ON_CLICK CHANGE_TO, one NAVIGATE, AFTER_TIMEOUT screens,
plus synthetic shapes for the actions the Assistant file does not use
(SET_VARIABLE, CONDITIONAL, URL, overlays, back/close) so the full
support matrix stays covered. Parsing covers both the modern
``interactions`` (trigger + multiple actions) and legacy ``reactions``
(trigger + action) REST shapes. Runtime evidence is deterministic
input sequences asserting scene/state only — no images.
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_components import build_component_library
from luvatrix_core.core.figma_document import (
    CanvasNode,
    ConditionalAction,
    FigmaInteraction,
    NodeAction,
    SetVariableAction,
    UrlAction,
    parse_figma_document,
)
from luvatrix_core.core.figma_interactions import (
    InteractionEngine,
    InteractionEvent,
)
from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
from luvatrix_core.core.figma_variables import VariableStore, parse_variable_snapshot
from luvatrix_core.core.scene_graph import ClearNode
from luvatrix_core.core.scene_graph import RectNode
from luvatrix_core.core.scene_graph import RoundedRectNode
from luvatrix_core.core.scene_graph import TextNode as SceneTextNode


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


def _variant(node_id: str, name: str, x: float, y: float, fill: str, text_name: str) -> dict:
    return {
        "id": node_id,
        "name": name,
        "type": "COMPONENT",
        "absoluteBoundingBox": {"x": x, "y": y, "width": 662, "height": 56},
        "relativeTransform": [[1, 0, x], [0, 1, y]],
        "fills": [_solid(fill)],
        "cornerRadius": 8,
        "children": [
            {
                "id": f"{node_id};{text_name}",
                "name": text_name,
                "type": "TEXT",
                "absoluteBoundingBox": {"x": x + 12, "y": y + 10, "width": 320, "height": 20},
                "relativeTransform": [[1, 0, 12], [0, 1, 10]],
                "characters": f"Template {text_name}",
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
            }
        ],
    }


class InteractionEngineOverlayGeometryTests(unittest.TestCase):
    """Overlay placement against a non-origin current frame (RUST-06 finding)."""

    def _document(self) -> dict[str, object]:
        return {
            "name": "Overlay geometry fixture",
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
                        "prototypeStartNodeID": "9200:1",
                        "children": [
                            {
                                "id": "9200:1",
                                "name": "Home",
                                "type": "FRAME",
                                # Current frame NOT at the canvas origin.
                                "absoluteBoundingBox": {"x": 1000, "y": 500, "width": 480, "height": 360},
                                "relativeTransform": [[1, 0, 1000], [0, 1, 500]],
                                "fills": [],
                                "children": [
                                    {
                                        "id": "9200:2",
                                        "name": "open modal",
                                        "type": "FRAME",
                                        "absoluteBoundingBox": {"x": 1020, "y": 520, "width": 100, "height": 40},
                                        "relativeTransform": [[1, 0, 20], [0, 1, 20]],
                                        "fills": [_solid("#699a89")],
                                        "interactions": [
                                            {
                                                "trigger": {"type": "ON_CLICK"},
                                                "actions": [_navigate("9200:20", "OVERLAY")],
                                            }
                                        ],
                                    }
                                ],
                            },
                            {
                                "id": "9200:20",
                                "name": "Modal",
                                "type": "FRAME",
                                # Canvas position: 80,60 relative to Home.
                                "absoluteBoundingBox": {"x": 1080, "y": 560, "width": 300, "height": 100},
                                "relativeTransform": [[1, 0, 1080], [0, 1, 560]],
                                "fills": [_solid("#ffffff")],
                                "children": [
                                    {
                                        "id": "9200:21",
                                        "name": "close",
                                        "type": "FRAME",
                                        # Canvas 1300,600 -> 300,100 relative to Home.
                                        "absoluteBoundingBox": {"x": 1300, "y": 600, "width": 30, "height": 30},
                                        "relativeTransform": [[1, 0, 220], [0, 1, 40]],
                                        "fills": [_solid("#b91c1c")],
                                        "interactions": [
                                            {
                                                "trigger": {"type": "ON_CLICK"},
                                                "actions": [_navigate("9200:20", "CLOSE_OVERLAY")],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        }

    def test_overlay_paints_relative_to_current_frame_origin(self) -> None:
        document = parse_figma_document(self._document())
        library = build_component_library(document)
        engine = InteractionEngine(document, library=library)

        _click(engine, 40, 40)  # the "open modal" button, Home-relative coords

        self.assertEqual(engine.overlays, ("9200:20",))
        mapping = engine.render()

        # The overlay paints at its position RELATIVE to the current frame
        # (1080,560) - (1000,500) = (80,60), not at raw canvas coordinates.
        # The modal's own fill is the overlay mapping's ClearNode, which the
        # compositing drops by design (no whole-canvas re-clear), so the
        # assertion target is the close button — canvas (1300,600) ->
        # frame-relative (300,100).
        close_rects = [
            n for n in mapping.frame.nodes if isinstance(n, RectNode) and (n.x, n.y) == (300.0, 100.0)
        ]
        self.assertEqual(len(close_rects), 1)
        raw_canvas_rects = [
            n for n in mapping.frame.nodes if isinstance(n, RectNode) and (n.x, n.y) == (1300.0, 600.0)
        ]
        self.assertEqual(len(raw_canvas_rects), 0)

    def test_overlay_hit_tests_in_frame_relative_space(self) -> None:
        document = parse_figma_document(self._document())
        library = build_component_library(document)
        engine = InteractionEngine(document, library=library)

        _click(engine, 40, 40)  # open the overlay
        _click(engine, 315, 115)  # the close button at Home-relative (300,100)+center

        self.assertEqual(engine.overlays, ())


def _navigate(destination: str, navigation: str = "NAVIGATE") -> dict:
    return {"type": "NODE", "destinationId": destination, "navigation": navigation, "transition": None}


def _document() -> dict[str, object]:
    """Home/Detail/Modal prototype with the full action vocabulary."""
    return {
        "name": "Prototype fixture",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "0:1",
                    "name": "Page",
                    "type": "CANVAS",
                    "background": [_solid("#fafaf9")],
                    "prototypeStartNodeID": "9000:1",
                    "children": [
                        {
                            "id": "2:35786",
                            "name": "task",
                            "type": "COMPONENT_SET",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 700, "height": 200},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "children": [
                                _variant("2:35787", "State=Default", 0, 0, "#ffffff", "title"),
                                _variant("2:35793", "State=Hover", 0, 70, "#f1f1ea", "title"),
                                _variant("2:35799", "State=Click", 0, 140, "#ebeceb", "title"),
                            ],
                        },
                        {
                            "id": "9000:1",
                            "name": "Home",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 480, "height": 360},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#fafaf9")],
                            "children": [
                                {
                                    "id": "9000:2",
                                    "name": "row",
                                    "type": "INSTANCE",
                                    "componentId": "2:35787",
                                    "absoluteBoundingBox": {"x": 20, "y": 20, "width": 662, "height": 56},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 20]],
                                    "fills": [],
                                    "children": [],
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_HOVER"},
                                            "actions": [_navigate("2:35793", "CHANGE_TO")],
                                        },
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [_navigate("2:35799", "CHANGE_TO")],
                                        },
                                    ],
                                },
                                {
                                    "id": "9000:3",
                                    "name": "go",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 100, "width": 100, "height": 40},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 100]],
                                    "fills": [_solid("#699a89")],
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_CLICK"},
                                            "actions": [
                                                _navigate("9000:9"),
                                                {
                                                    "type": "SET_VARIABLE",
                                                    "variableId": "VariableID:abc123/10064:1",
                                                    "variableValue": True,
                                                },
                                                {"type": "CONDITIONAL", "conditionalId": "c1"},
                                            ],
                                        },
                                    ],
                                },
                                {
                                    "id": "9000:4",
                                    "name": "ghost",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 160, "width": 100, "height": 40},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 160]],
                                    "fills": [_solid("#ebeceb")],
                                    "interactions": [
                                        {
                                            "trigger": {"type": "ON_HOVER"},
                                            "actions": [{"type": "OPEN_URL", "url": "https://example.test"}],
                                        },
                                        {
                                            "trigger": {"type": "TELEPORT"},
                                            "actions": [_navigate("9000:9")],
                                        },
                                    ],
                                },
                                {
                                    "id": "9000:5",
                                    "name": "auto",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 220, "width": 100, "height": 40},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 220]],
                                    "fills": [_solid("#ca8a04")],
                                    "interactions": [
                                        {
                                            "trigger": {"type": "AFTER_TIMEOUT"},
                                            "actions": [_navigate("9000:9")],
                                        }
                                    ],
                                },
                                {
                                    "id": "9000:7",
                                    "name": "check",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 320, "width": 100, "height": 30},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 320]],
                                    "fills": [_solid("#bec0bf")],
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [{"type": "CONDITIONAL", "conditionalId": "c1"}]}
                                    ],
                                },
                                {
                                    "id": "9000:6",
                                    "name": "legacy",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 280, "width": 100, "height": 40},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 280]],
                                    "fills": [_solid("#48816d")],
                                    "reactions": [
                                        {
                                            "trigger": {"type": "ON_PRESS"},
                                            "action": _navigate("9000:9"),
                                        }
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "9000:9",
                            "name": "Detail",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 480, "height": 360},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#ffffff")],
                            "children": [
                                {
                                    "id": "9000:10",
                                    "name": "back",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 20, "width": 80, "height": 32},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 20]],
                                    "fills": [_solid("#bec0bf")],
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [_navigate("9000:1", "BACK")]}
                                    ],
                                },
                                {
                                    "id": "9000:11",
                                    "name": "open modal",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 80, "width": 100, "height": 40},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 80]],
                                    "fills": [_solid("#ca8a04")],
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [_navigate("9000:20", "OVERLAY")]}
                                    ],
                                },
                                {
                                    "id": "9000:12",
                                    "name": "deep",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 20, "y": 140, "width": 100, "height": 40},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 140]],
                                    "fills": [_solid("#ebeceb")],
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [_navigate("9000:30", "SCROLL_TO")]}
                                    ],
                                },
                            ],
                        },
                        {
                            "id": "9000:20",
                            "name": "Modal",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 90, "y": 130, "width": 300, "height": 100},
                            "relativeTransform": [[1, 0, 90], [0, 1, 130]],
                            "fills": [_solid("#ffffff")],
                            "children": [
                                {
                                    "id": "9000:21",
                                    "name": "close",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 350, "y": 140, "width": 30, "height": 30},
                                    "relativeTransform": [[1, 0, 260], [0, 1, 10]],
                                    "fills": [_solid("#b91c1c")],
                                    "interactions": [
                                        {"trigger": {"type": "ON_CLICK"}, "actions": [_navigate("9000:20", "CLOSE_OVERLAY")]}
                                    ],
                                }
                            ],
                        },
                        {
                            "id": "9000:30",
                            "name": "Deep section",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 400, "width": 480, "height": 200},
                            "relativeTransform": [[1, 0, 0], [0, 1, 400]],
                            "fills": [_solid("#f1f1ea")],
                        },
                    ],
                }
            ],
        },
        "conditionals": {
            "c1": {
                "actionA": {"type": "SET_VARIABLE", "variableId": "VariableID:abc123/10064:2", "variableValue": "then"},
                "actionB": {"type": "SET_VARIABLE", "variableId": "VariableID:abc123/10064:2", "variableValue": "else"},
                "expression": {"type": "BOOLEAN", "variableId": "VariableID:abc123/10064:1"},
            }
        },
        "components": {
            "2:35787": {"key": "k-1", "name": "task", "componentSetId": "2:35786"},
            "2:35793": {"key": "k-2", "name": "task", "componentSetId": "2:35786"},
            "2:35799": {"key": "k-3", "name": "task", "componentSetId": "2:35786"},
        },
        "componentSets": {"2:35786": {"key": "s-task", "name": "task"}},
    }


def make_engine(document_data: dict[str, object] | None = None):
    document = parse_figma_document(document_data or _document())
    library = build_component_library(document)
    engine = InteractionEngine(document, library=library)
    return document, engine


def _click(engine: InteractionEngine, x: float, y: float) -> None:
    engine.dispatch(InteractionEvent(type="pointer_down", x=x, y=y))
    engine.dispatch(InteractionEvent(type="pointer_up", x=x, y=y))


class InteractionParsingTests(unittest.TestCase):
    def test_parse_change_to_hover_and_click_variants(self) -> None:
        document, engine = make_engine()
        row = document.find_by_id("9000:2")
        assert row is not None
        self.assertEqual(len(row.interactions), 2)
        hover, click = row.interactions
        self.assertIsInstance(hover, FigmaInteraction)
        self.assertEqual(hover.trigger.type, "ON_HOVER")
        self.assertEqual(hover.actions, (NodeAction(destination_id="2:35793", navigation="CHANGE_TO", transition_type=None, duration=None),))
        self.assertEqual(click.trigger.type, "ON_CLICK")
        self.assertEqual(click.actions[0].destination_id, "2:35799")

    def test_parse_multiple_actions_per_trigger(self) -> None:
        document, engine = make_engine()
        go = document.find_by_id("9000:3")
        assert go is not None
        click = go.interactions[0]
        self.assertEqual(len(click.actions), 3)
        navigate, set_var, conditional = click.actions
        self.assertIsInstance(navigate, NodeAction)
        self.assertEqual((navigate.destination_id, navigate.navigation), ("9000:9", "NAVIGATE"))
        self.assertEqual(
            set_var,
            SetVariableAction(variable_id="VariableID:abc123/10064:1", value=True),
        )
        self.assertIsInstance(conditional, ConditionalAction)
        self.assertEqual(conditional.then_actions[0].value, "then")
        self.assertEqual(conditional.else_actions[0].value, "else")

    def test_parse_legacy_reactions(self) -> None:
        document, engine = make_engine()
        legacy = document.find_by_id("9000:6")
        assert legacy is not None
        self.assertEqual(len(legacy.interactions), 1)
        press = legacy.interactions[0]
        self.assertEqual(press.trigger.type, "ON_PRESS")
        self.assertEqual(press.actions[0].destination_id, "9000:9")

    def test_parse_unsupported_trigger_and_action_warn(self) -> None:
        document, engine = make_engine()
        ghost = document.find_by_id("9000:4")
        assert ghost is not None
        # The OPEN_URL action and the TELEPORT trigger both parse tolerantly:
        # the URL action is typed, the teleport trigger is kept raw, and the
        # document collects warnings for both unsupported kinds.
        self.assertEqual(ghost.interactions[0].trigger.type, "ON_HOVER")
        self.assertIsInstance(ghost.interactions[0].actions[0], UrlAction)
        self.assertEqual(ghost.interactions[1].trigger.type, "TELEPORT")
        self.assertTrue(any("TELEPORT" in warning for warning in document.warnings))
        self.assertTrue(any("OPEN_URL" in warning for warning in document.warnings))

    def test_canvas_prototype_start_node_parses(self) -> None:
        document, engine = make_engine()
        canvas = document.canvases()[0]
        self.assertIsInstance(canvas, CanvasNode)
        self.assertEqual(canvas.prototype_start_node_id, "9000:1")


class InteractionEngineNavigationTests(unittest.TestCase):
    def test_start_frame_from_prototype_start_node(self) -> None:
        _document_parsed, engine = make_engine()
        self.assertEqual(engine.current_frame_id, "9000:1")

    def test_click_navigates_and_back_returns(self) -> None:
        _document_parsed, engine = make_engine()

        _click(engine, 60, 110)  # the "go" frame

        self.assertEqual(engine.current_frame_id, "9000:9")
        self.assertEqual(engine.back_stack, ("9000:1",))

        _click(engine, 50, 36)  # the "back" frame in Detail

        self.assertEqual(engine.current_frame_id, "9000:1")
        self.assertEqual(engine.back_stack, ())

    def test_press_trigger_navigates(self) -> None:
        _document_parsed, engine = make_engine()

        engine.dispatch(InteractionEvent(type="pointer_down", x=60, y=290))  # "legacy" ON_PRESS

        self.assertEqual(engine.current_frame_id, "9000:9")

    def test_timeout_trigger_navigates(self) -> None:
        _document_parsed, engine = make_engine()

        engine.dispatch(InteractionEvent(type="timeout"))  # "auto": AFTER_TIMEOUT -> NAVIGATE

        self.assertEqual(engine.current_frame_id, "9000:9")

    def test_overlay_open_and_close(self) -> None:
        _document_parsed, engine = make_engine()

        _click(engine, 60, 110)  # navigate to Detail
        _click(engine, 60, 100)  # "open modal" -> overlay

        self.assertEqual(engine.overlays, ("9000:20",))

        _click(engine, 365, 155)  # "close" inside the overlay

        self.assertEqual(engine.overlays, ())
        self.assertEqual(engine.current_frame_id, "9000:9")

    def test_render_with_open_overlay_composites_without_crashing(self) -> None:
        """Alec's 12:05p go: rendering with an overlay open crashed.

        The overlay mapping's ClearNode reached _shift_node, whose fallback
        branch passed z_index to replace() — ClearNode has no z_index field,
        so engine.render() raised TypeError whenever any overlay was open.
        """
        _document_parsed, engine = make_engine()

        _click(engine, 60, 110)  # navigate to Detail
        _click(engine, 60, 100)  # "open modal" -> overlay
        self.assertEqual(engine.overlays, ("9000:20",))

        mapping = engine.render()

        # Exactly one clear — the base frame's. The overlay's ClearNode must
        # be dropped: keeping it would repaint the whole canvas and wipe the
        # base screen underneath.
        clears = [n for n in mapping.frame.nodes if isinstance(n, ClearNode)]
        self.assertEqual(len(clears), 1)

        # The overlay paints at its canvas position on top of the base.
        close_rects = [
            n
            for n in mapping.frame.nodes
            if isinstance(n, RectNode) and (n.x, n.y) == (350.0, 140.0) and n.color_rgba == (185, 28, 28, 255)
        ]
        self.assertEqual(len(close_rects), 1)
        # The base screen is still painted underneath.
        back_rects = [
            n for n in mapping.frame.nodes if isinstance(n, RectNode) and (n.x, n.y) == (20.0, 20.0)
        ]
        self.assertEqual(len(back_rects), 1)
        # Overlay nodes sit above the base layer.
        self.assertGreater(close_rects[0].z_index, back_rects[0].z_index)
    def test_conditional_expression_normalizes_short_refs(self) -> None:
        """RUST-06-relayed finding: short-ref conditions always took else.

        SET_VARIABLE writes the store-normalized (full) id, while the
        CONDITIONAL expression read the raw id — so a conditional whose
        expression referenced the same variable by short ref missed the
        store and fell through to the else branch.
        """
        document_data: dict[str, object] = {
            "name": "Conditional normalization fixture",
            "conditionals": {
                "c9": {
                    "actionA": {
                        "type": "SET_VARIABLE",
                        "variableId": "VariableID:abc123/10064:2",
                        "variableValue": "then",
                    },
                    "actionB": {
                        "type": "SET_VARIABLE",
                        "variableId": "VariableID:abc123/10064:2",
                        "variableValue": "else",
                    },
                    "expression": {"type": "BOOLEAN", "variableId": "abc123/10064"},
                }
            },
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
                        "prototypeStartNodeID": "9100:1",
                        "children": [
                            {
                                "id": "9100:1",
                                "name": "Home",
                                "type": "FRAME",
                                "absoluteBoundingBox": {"x": 0, "y": 0, "width": 480, "height": 360},
                                "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                                "fills": [],
                                "children": [
                                    {
                                        "id": "9100:2",
                                        "name": "setter",
                                        "type": "FRAME",
                                        "absoluteBoundingBox": {"x": 20, "y": 20, "width": 100, "height": 40},
                                        "relativeTransform": [[1, 0, 20], [0, 1, 20]],
                                        "fills": [],
                                        "interactions": [
                                            {
                                                "trigger": {"type": "ON_CLICK"},
                                                "actions": [
                                                    {
                                                        "type": "SET_VARIABLE",
                                                        "variableId": "abc123/10064",
                                                        "variableValue": True,
                                                    },
                                                    {"type": "CONDITIONAL", "conditionalId": "c9"},
                                                ],
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
        }
        snapshot = parse_variable_snapshot(
            {
                "variables": {
                    "VariableID:abc123/10064:1": {
                        "id": "VariableID:abc123/10064:1",
                        "refId": "abc123/10064",
                        "name": "Test/toggle",
                        "resolvedType": "FLOAT",
                        "collection": {"id": "VariableCollectionId:def456/117:341", "name": "Typography"},
                        "valuesByMode": {"7:3": {"modeName": "Value", "value": 0}},
                    }
                },
                "collections": {
                    "VariableCollectionId:def456/117:341": {
                        "id": "VariableCollectionId:def456/117:341",
                        "name": "Typography",
                        "defaultModeId": "7:3",
                        "modes": [{"modeId": "7:3", "name": "Value"}],
                    }
                },
                "refIndex": {"abc123/10064": ["VariableID:abc123/10064:1"]},
            }
        )
        document = parse_figma_document(document_data)
        library = build_component_library(document)
        store = VariableStore(snapshot)
        engine = InteractionEngine(document, library=library, variable_store=store)

        _click(engine, 60, 40)

        # SET_VARIABLE wrote under the normalized full id...
        self.assertIn("VariableID:abc123/10064:1", engine.variables)
        # ...so the short-ref conditional expression must find it and run then.
        self.assertEqual(engine.variables["VariableID:abc123/10064:2"], "then")

    def test_scroll_to_sets_content_offset(self) -> None:
        _document_parsed, engine = make_engine()

        _click(engine, 60, 110)   # to Detail
        _click(engine, 60, 160)   # "deep" -> SCROLL_TO 9000:30

        self.assertEqual(engine.content_offset, (0.0, 400.0))

    def test_hover_swaps_variant_state_and_repaints(self) -> None:
        document, engine = make_engine()

        engine.dispatch(InteractionEvent(type="pointer_move", x=100, y=40))  # inside "row"

        self.assertEqual(engine.instance_variants["9000:2"], "2:35793")
        mapping = engine.render()
        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        self.assertTrue(any(n.color_rgba == (241, 241, 234, 255) for n in rounded))

        engine.dispatch(InteractionEvent(type="pointer_move", x=10, y=200))  # leave (outside the 662px row)
        self.assertNotIn("9000:2", engine.instance_variants)

        _click(engine, 100, 40)  # ON_CLICK -> Click variant sticks
        self.assertEqual(engine.instance_variants["9000:2"], "2:35799")
        mapping = engine.render()
        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        self.assertTrue(any(n.color_rgba == (235, 236, 235, 255) for n in rounded))

    def test_set_variable_and_conditional_dispatch(self) -> None:
        _document_parsed, engine = make_engine()

        _click(engine, 60, 110)  # "go": NAVIGATE + SET_VARIABLE(true) + CONDITIONAL

        self.assertEqual(engine.variables["VariableID:abc123/10064:1"], True)
        # The conditional's boolean expression sees the just-set variable,
        # so the "then" branch runs.
        self.assertEqual(engine.variables["VariableID:abc123/10064:2"], "then")

        # The else branch: flip the variable and click the dedicated "check"
        # button, whose only action is the conditional.
        engine.current_frame_id = "9000:1"
        engine.variables["VariableID:abc123/10064:1"] = False
        _click(engine, 60, 335)
        self.assertEqual(engine.variables["VariableID:abc123/10064:2"], "else")

    def test_unsupported_action_and_trigger_warn_once_and_noop(self) -> None:
        document, engine = make_engine()

        engine.dispatch(InteractionEvent(type="pointer_move", x=60, y=180))  # hover "ghost" -> OPEN_URL
        engine.dispatch(InteractionEvent(type="pointer_down", x=60, y=180))

        self.assertEqual(engine.current_frame_id, "9000:1")  # teleport trigger never fired
        # Runtime warnings use once-per-kind naming: URL actions warn as URL
        # once; the unsupported TELEPORT trigger stays a document-level parse
        # warning (it never matches a dispatched trigger, so it can never fire).
        self.assertEqual(engine.warnings, ("URL",))
        document = parse_figma_document(_document())
        self.assertTrue(any("TELEPORT" in warning for warning in document.warnings))

    def test_render_reflects_variable_bound_variant(self) -> None:
        # Variant state changes flow through the mapping: the engine render
        # matches a direct mapping with the same variant override.
        document, engine = make_engine()
        root = document.find_by_id("9000:1")
        assert root is not None
        library = build_component_library(document)

        _click(engine, 100, 40)  # Click state on the row instance

        engine_mapping = engine.render()
        direct_mapping = map_figma_frame_to_scene(
            root,
            component_library=library,
            variant_overrides={"9000:2": {"State": "Click"}},
        )
        self.assertEqual(
            [type(n) for n in engine_mapping.frame.nodes],
            [type(n) for n in direct_mapping.frame.nodes],
        )
        texts = [n.text for n in engine_mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertIn("Template title", texts)


if __name__ == "__main__":
    unittest.main()