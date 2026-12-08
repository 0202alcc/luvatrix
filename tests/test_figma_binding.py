"""Slot and data binding tests (figma-5).

Fixtures derive from the frozen Assistant inventory: task/artifact list
rows appear as homogeneous instance sequences, and slot nodes ("Tree",
"Actions slot") are the live-data regions they sit in. Covers repeat
template discovery, pitch derivation from the dump's row sequence, row
binding with variant properties and text-by-name data, and the mapping
integration that renders bound rows in place of the template sequence.
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_binding import (
    apply_text_bindings,
    bind_repeat_region,
    find_repeat_templates,
)
from luvatrix_core.core.figma_components import build_component_library
from luvatrix_core.core.figma_document import (
    InstanceNode,
    NodeKind,
    parse_figma_document,
)
from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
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


def _instance(node_id: str, component_id: str, x: float, y: float) -> dict:
    return {
        "id": node_id,
        "name": "row",
        "type": "INSTANCE",
        "componentId": component_id,
        "absoluteBoundingBox": {"x": x, "y": y, "width": 662, "height": 56},
        "relativeTransform": [[1, 0, x], [0, 1, y]],
        "fills": [],
        "children": [],
    }


def _document() -> dict[str, object]:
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
                            "id": "2:35786",
                            "name": "task",
                            "type": "COMPONENT_SET",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 694, "height": 248},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "children": [
                                _variant("2:35787", "State=Default", 16, 16, "#ffffff", "title"),
                                _variant("2:35793", "State=Hover", 16, 96, "#f1f1ea", "title"),
                                _variant("2:35799", "State=Click", 16, 176, "#ebeceb", "title"),
                            ],
                        },
                        {
                            "id": "15:44701",
                            "name": "Artifact",
                            "type": "COMPONENT_SET",
                            "absoluteBoundingBox": {"x": 733, "y": 0, "width": 700, "height": 200},
                            "relativeTransform": [[1, 0, 733], [0, 1, 0]],
                            "children": [
                                _variant("15:44702", "Type=Document, State=Default", 749, 16, "#ffffff", "name"),
                                _variant("15:44720", "Type=Drawing, State=Default", 749, 88, "#ffffff", "name"),
                                _variant("15:44747", "Type=Table, State=Hover", 1108, 160, "#f1f1ea", "name"),
                            ],
                        },
                        {
                            "id": "7000:1",
                            "name": "Main page",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid("#fafaf9")],
                            "children": [
                                {
                                    "id": "7000:2",
                                    "name": "Tasks region",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 40, "y": 60, "width": 700, "height": 200},
                                    "relativeTransform": [[1, 0, 40], [0, 1, 60]],
                                    "fills": [],
                                    "children": [
                                        _instance("7000:3", "2:35787", 40, 80),
                                        _instance("7000:4", "2:35787", 40, 144),
                                    ],
                                },
                                {
                                    "id": "7000:5",
                                    "name": "Rows slot",
                                    "type": "SLOT",
                                    "absoluteBoundingBox": {"x": 40, "y": 300, "width": 700, "height": 200},
                                    "relativeTransform": [[1, 0, 40], [0, 1, 300]],
                                    "children": [
                                        _instance("7000:6", "15:44702", 40, 320),
                                        _instance("7000:7", "15:44702", 40, 384),
                                    ],
                                },
                                {
                                    "id": "7000:8",
                                    "name": "mixed",
                                    "type": "FRAME",
                                    "absoluteBoundingBox": {"x": 40, "y": 560, "width": 700, "height": 80},
                                    "relativeTransform": [[1, 0, 40], [0, 1, 560]],
                                    "fills": [],
                                    "children": [
                                        _instance("7000:9", "2:35787", 40, 580),
                                        {
                                            "id": "7000:10",
                                            "name": "header",
                                            "type": "TEXT",
                                            "absoluteBoundingBox": {"x": 60, "y": 640, "width": 200, "height": 20},
                                            "relativeTransform": [[1, 0, 20], [0, 1, 80]],
                                            "characters": "Not a list",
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
                                },
                            ],
                        },
                    ],
                }
            ],
        },
        "components": {
            "2:35787": {"key": "k-1", "name": "task", "componentSetId": "2:35786"},
            "2:35793": {"key": "k-2", "name": "task", "componentSetId": "2:35786"},
            "2:35799": {"key": "k-3", "name": "task", "componentSetId": "2:35786"},
            "15:44702": {"key": "k-4", "name": "Artifact", "componentSetId": "15:44701"},
            "15:44720": {"key": "k-5", "name": "Artifact", "componentSetId": "15:44701"},
            "15:44747": {"key": "k-7", "name": "Artifact", "componentSetId": "15:44701"},
        },
        "componentSets": {
            "2:35786": {"key": "s-task", "name": "task"},
            "15:44701": {"key": "s-artifact", "name": "Artifact"},
        },
    }


def _library_and_root():
    document = parse_figma_document(_document())
    library = build_component_library(document)
    root = document.find_by_id("7000:1")
    assert root is not None
    return document, library, root


class RepeatTemplateDiscoveryTests(unittest.TestCase):
    def test_find_repeat_templates_over_homogeneous_regions(self) -> None:
        _document_parsed, library, root = _library_and_root()

        templates = find_repeat_templates(root, library)
        by_id = {template.region.id: template for template in templates}
        self.assertEqual(set(by_id), {"7000:2", "7000:5"})
        self.assertEqual(by_id["7000:2"].component_set.id, "2:35786")
        self.assertEqual([row.id for row in by_id["7000:2"].rows], ["7000:3", "7000:4"])
        self.assertEqual(by_id["7000:5"].component_set.id, "15:44701")

    def test_pitch_derives_from_consecutive_rows(self) -> None:
        _document_parsed, library, root = _library_and_root()

        templates = {template.region.id: template for template in find_repeat_templates(root, library)}
        # Rows at y 80 and 144 -> pitch 64 (56px row + 8px gap).
        self.assertEqual(templates["7000:2"].pitch, 64.0)

    def test_mixed_regions_are_not_templates(self) -> None:
        _document_parsed, library, root = _library_and_root()

        templates = {template.region.id for template in find_repeat_templates(root, library)}
        self.assertNotIn("7000:8", templates)


class TextBindingTests(unittest.TestCase):
    def test_apply_text_bindings_replaces_characters_by_node_name(self) -> None:
        document = parse_figma_document(_document())
        task_default = document.find_by_id("2:35787")
        assert task_default is not None

        bound = apply_text_bindings(task_default, {"title": "Ship the parity gate"})

        text = bound.find_by_id("2:35787;title")
        assert text is not None
        self.assertEqual(text.characters, "Ship the parity gate")
        # The original document tree is untouched.
        original = document.find_by_id("2:35787;title")
        assert original is not None
        self.assertEqual(original.characters, "Template title")

    def test_apply_text_bindings_ignores_unknown_keys(self) -> None:
        document = parse_figma_document(_document())
        task_default = document.find_by_id("2:35787")
        assert task_default is not None

        bound = apply_text_bindings(task_default, {"missing": "value"})

        text = bound.find_by_id("2:35787;title")
        assert text is not None
        self.assertEqual(text.characters, "Template title")


class BindRepeatRegionTests(unittest.TestCase):
    def test_bind_repeat_region_emits_bound_rows_at_pitch_intervals(self) -> None:
        _document_parsed, library, root = _library_and_root()
        region = root.find_by_id("7000:2")
        assert region is not None

        rows = bind_repeat_region(
            region,
            [
                {"properties": {"State": "Default"}, "data": {"title": "Ship the parity gate"}},
                {"properties": {"State": "Hover"}, "data": {"title": "Wire drive-next demo"}},
                {"data": {"title": "Review the stack"}},
            ],
            library,
        )

        self.assertEqual(len(rows), 3)
        positions = [row.box.y if row.box else None for row in rows]
        self.assertEqual(positions, [80.0, 144.0, 208.0])
        texts = [row.find_by_id("2:35787;title") for row in rows]
        self.assertEqual([text.characters if text else None for text in texts],
                         ["Ship the parity gate", "Wire drive-next demo", "Review the stack"])
        # Hover record selects the hover variant paints.
        assert rows[1] is not None
        self.assertEqual(rows[1].fills[0].hex_color, "#F1F1EA")

    def test_bind_repeat_region_with_empty_records_clears_the_region(self) -> None:
        _document_parsed, library, root = _library_and_root()
        region = root.find_by_id("7000:2")
        assert region is not None

        self.assertEqual(bind_repeat_region(region, [], library), ())


class MappingIntegrationTests(unittest.TestCase):
    def test_mapping_renders_bound_rows_in_place_of_the_template_sequence(self) -> None:
        _document_parsed, library, root = _library_and_root()

        mapping = map_figma_frame_to_scene(
            root,
            component_library=library,
            repeat_bindings={
                "7000:2": [
                    {"data": {"title": "Row one"}},
                    {"properties": {"State": "Click"}, "data": {"title": "Row two"}},
                ],
            },
        )

        texts = [n for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertEqual(
            sorted(t.text for t in texts if t.text in ("Row one", "Row two")),
            ["Row one", "Row two"],
        )
        # Bound region's template rows are replaced; the only remaining
        # "Template title" comes from the mixed frame's instance.
        self.assertEqual(texts.count("Template title"), 1)
        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        whites = [n for n in rounded if n.color_rgba == (255, 255, 255, 255)]
        clicks = [n for n in rounded if n.color_rgba == (235, 236, 235, 255)]
        self.assertEqual(len(whites), 4)
        self.assertEqual(len(clicks), 1)

    def test_mapping_with_slot_binding_uses_the_same_conventions(self) -> None:
        _document_parsed, library, root = _library_and_root()

        mapping = map_figma_frame_to_scene(
            root,
            component_library=library,
            repeat_bindings={
                "7000:5": [
                    {"data": {"name": "Requirements spec"}},
                    {"properties": {"Type": "Table", "State": "Hover"}, "data": {"name": "Capacity table"}},
                ],
            },
        )

        texts = [n.text for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertIn("Requirements spec", texts)
        self.assertIn("Capacity table", texts)
        self.assertNotIn("Template name", texts)
        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        self.assertTrue(any(n.color_rgba == (241, 241, 234, 255) for n in rounded))

    def test_unbound_regions_keep_template_expansion(self) -> None:
        _document_parsed, library, root = _library_and_root()

        mapping = map_figma_frame_to_scene(root, component_library=library)

        texts = [n.text for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertEqual(
            sorted(set(t for t in texts if t.startswith("Template"))),
            ["Template name", "Template title"],
        )
        self.assertEqual(texts.count("Template title"), 3)
        self.assertEqual(texts.count("Template name"), 2)
        # The mixed frame still expands its single instance plus its text.
        self.assertIn("Not a list", texts)

    def test_mapping_repeat_requires_a_component_library(self) -> None:
        _document_parsed, _library, root = _library_and_root()

        with self.assertRaises(ValueError):
            map_figma_frame_to_scene(root, repeat_bindings={"7000:2": [{"data": {"title": "Row"}}]})


if __name__ == "__main__":
    unittest.main()