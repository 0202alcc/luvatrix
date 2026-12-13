"""Component instance and variant resolution tests (figma-4).

Fixtures derive from the frozen Local components inventory: the `task`
component set (State=Default/Hover/Click) and the `Artifact` component
set (Type=Document/Drawing/Table x State=Default/Hover), with a page
frame that places collapsed instances of them. Covers component-set
resolution from the document reference maps, variant selection by
properties (subset match on State/Type), default-state selection,
expansion of collapsed instances into rebased synthetic subtrees for
mapping, render-time state overrides through the scene mapping, and
hidden-layer handling inside variants.
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_components import (
    ComponentLibrary,
    ComponentVariant,
    build_component_library,
)
from luvatrix_core.core.figma_document import (
    ComponentNode,
    FrameNode,
    InstanceNode,
    NodeKind,
    parse_figma_document,
)
from luvatrix_core.core.figma_scene import map_figma_frame_to_scene
from luvatrix_core.core.scene_graph import RectNode, RoundedRectNode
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


def _variant_component(node_id: str, name: str, x: float, y: float, fill: str, children: list[dict]) -> dict:
    return {
        "id": node_id,
        "name": name,
        "type": "COMPONENT",
        "absoluteBoundingBox": {"x": x, "y": y, "width": 662, "height": 56},
        "relativeTransform": [[1, 0, x], [0, 1, y]],
        "fills": [_solid(fill)],
        "cornerRadius": 8,
        "children": children,
    }


def _task_text(name: str, characters: str) -> dict:
    return {
        "id": f"t:{name}",
        "name": name,
        "type": "TEXT",
        "absoluteBoundingBox": {"x": 28, "y": 26, "width": 320, "height": 20},
        "relativeTransform": [[1, 0, 12], [0, 1, 10]],
        "characters": characters,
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


def _check_icon(node_id: str, x: float, visible: bool = True) -> dict:
    return {
        "id": node_id,
        "name": "check",
        "type": "RECTANGLE",
        "visible": visible,
        "absoluteBoundingBox": {"x": x, "y": 26, "width": 16, "height": 16},
        "relativeTransform": [[1, 0, x - 16], [0, 1, 10]],
        "fills": [_solid("#48816d")],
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
                                _variant_component(
                                    "2:35787",
                                    "State=Default",
                                    16,
                                    16,
                                    "#ffffff",
                                    [_task_text("title-default", "Implement Figma doc model"), _check_icon("c-default", 632, visible=False)],
                                ),
                                _variant_component(
                                    "2:35793",
                                    "State=Hover",
                                    16,
                                    96,
                                    "#f1f1ea",
                                    [_task_text("title-hover", "Implement Figma doc model"), _check_icon("c-hover", 632, visible=False)],
                                ),
                                _variant_component(
                                    "2:35799",
                                    "State=Click",
                                    16,
                                    176,
                                    "#ebeceb",
                                    [_task_text("title-click", "Implement Figma doc model"), _check_icon("c-click", 632, visible=True)],
                                ),
                            ],
                        },
                        {
                            "id": "15:44701",
                            "name": "Artifact",
                            "type": "COMPONENT_SET",
                            "absoluteBoundingBox": {"x": 733, "y": 0, "width": 726, "height": 232},
                            "relativeTransform": [[1, 0, 733], [0, 1, 0]],
                            "children": [
                                _variant_component(
                                    "15:44702",
                                    "Type=Document, State=Default",
                                    749,
                                    16,
                                    "#ffffff",
                                    [_task_text("doc", "Requirements spec")],
                                ),
                                _variant_component(
                                    "15:44720",
                                    "Type=Drawing, State=Default",
                                    749,
                                    88,
                                    "#ffffff",
                                    [_task_text("drawing", "Architecture sketch")],
                                ),
                                _variant_component(
                                    "15:44738",
                                    "Type=Table, State=Default",
                                    749,
                                    160,
                                    "#ffffff",
                                    [_task_text("table", "Capacity table")],
                                ),
                                _variant_component(
                                    "15:44747",
                                    "Type=Table, State=Hover",
                                    1108,
                                    160,
                                    "#f1f1ea",
                                    [_task_text("table-hover", "Capacity table")],
                                ),
                            ],
                        },
                        {
                            "id": "5000:1",
                            "name": "Task list",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 100, "y": 100, "width": 700, "height": 200},
                            "relativeTransform": [[1, 0, 100], [0, 1, 100]],
                            "fills": [],
                            "children": [
                                {
                                    "id": "5000:2",
                                    "name": "task",
                                    "type": "INSTANCE",
                                    "componentId": "2:35787",
                                    "absoluteBoundingBox": {"x": 120, "y": 120, "width": 662, "height": 56},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 20]],
                                    "fills": [],
                                    "children": [],
                                },
                                {
                                    "id": "5000:3",
                                    "name": "artifact",
                                    "type": "INSTANCE",
                                    "componentId": "15:44738",
                                    "absoluteBoundingBox": {"x": 120, "y": 190, "width": 662, "height": 56},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 90]],
                                    "fills": [],
                                    "children": [],
                                },
                                {
                                    "id": "5000:4",
                                    "name": "unresolved",
                                    "type": "INSTANCE",
                                    "componentId": "9999:1",
                                    "absoluteBoundingBox": {"x": 120, "y": 260, "width": 662, "height": 56},
                                    "relativeTransform": [[1, 0, 20], [0, 1, 160]],
                                    "fills": [_solid("#ca8a04")],
                                    "children": [],
                                },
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
            "15:44738": {"key": "k-6", "name": "Artifact", "description": "", "componentSetId": "15:44701"},
            "15:44747": {"key": "k-7", "name": "Artifact", "description": "", "componentSetId": "15:44701"},
        },
        "componentSets": {
            "2:35786": {"key": "s-task", "name": "task"},
            "15:44701": {"key": "s-artifact", "name": "Artifact"},
        },
    }


def _library() -> ComponentLibrary:
    return build_component_library(parse_figma_document(_document()))


def _instance(library: ComponentLibrary, node_id: str) -> InstanceNode:
    instance = library.document.find_by_id(node_id)
    assert isinstance(instance, InstanceNode)
    return instance


class ComponentLibraryResolutionTests(unittest.TestCase):
    def test_build_component_library_indexes_sets(self) -> None:
        library = _library()

        set_ids = set(library.component_sets)
        self.assertEqual(set_ids, {"2:35786", "15:44701"})

    def test_instance_resolves_to_its_component_set(self) -> None:
        library = _library()

        task_set = library.component_set_for(_instance(library, "5000:2"))
        assert task_set is not None
        self.assertEqual(task_set.id, "2:35786")
        self.assertEqual(task_set.name, "task")

        artifact_set = library.component_set_for(_instance(library, "5000:3"))
        assert artifact_set is not None
        self.assertEqual(artifact_set.id, "15:44701")

    def test_unresolvable_instance_returns_none(self) -> None:
        library = _library()

        self.assertIsNone(library.component_set_for(_instance(library, "5000:4")))
        self.assertEqual(library.variants_for(_instance(library, "5000:4")), ())
        self.assertIsNone(library.select_variant(_instance(library, "5000:4")))

    def test_variants_decode_state_and_type_properties(self) -> None:
        library = _library()

        task_variants = library.variants_for(_instance(library, "5000:2"))
        self.assertEqual(
            [variant.component.id for variant in task_variants],
            ["2:35787", "2:35793", "2:35799"],
        )
        self.assertEqual(
            [dict(variant.properties) for variant in task_variants],
            [{"State": "Default"}, {"State": "Hover"}, {"State": "Click"}],
        )

        artifact_variants = library.variants_for(_instance(library, "5000:3"))
        self.assertEqual(len(artifact_variants), 4)
        self.assertEqual(artifact_variants[0].properties, {"Type": "Document", "State": "Default"})
        self.assertIsInstance(artifact_variants[0], ComponentVariant)


class VariantSelectionTests(unittest.TestCase):
    def test_default_selection_prefers_state_default(self) -> None:
        library = _library()

        selected = library.select_variant(_instance(library, "5000:2"))
        assert selected is not None
        self.assertEqual(selected.component.id, "2:35787")
        self.assertEqual(selected.properties, {"State": "Default"})

    def test_selection_by_state_property(self) -> None:
        library = _library()

        hover = library.select_variant(_instance(library, "5000:2"), {"State": "Hover"})
        assert hover is not None
        self.assertEqual(hover.component.id, "2:35793")

        click = library.select_variant(_instance(library, "5000:2"), {"State": "Click"})
        assert click is not None
        self.assertEqual(click.component.id, "2:35799")

    def test_selection_by_type_subset_matches_first_state(self) -> None:
        library = _library()

        # The instance points at a Table variant; requesting Type only
        # matches the Default-state Table variant first (document order).
        table = library.select_variant(_instance(library, "5000:3"), {"Type": "Table"})
        assert table is not None
        self.assertEqual(table.component.id, "15:44738")

        drawing = library.select_variant(_instance(library, "5000:3"), {"Type": "Drawing"})
        assert drawing is not None
        self.assertEqual(drawing.component.id, "15:44720")

    def test_selection_by_multiple_properties(self) -> None:
        library = _library()

        selected = library.select_variant(_instance(library, "5000:3"), {"Type": "Table", "State": "Hover"})
        assert selected is not None
        self.assertEqual(selected.component.id, "15:44747")

    def test_selection_with_unknown_property_returns_none(self) -> None:
        library = _library()

        self.assertIsNone(library.select_variant(_instance(library, "5000:2"), {"State": "Disabled"}))
        self.assertIsNone(library.select_variant(_instance(library, "5000:2"), {"Flavor": "Salty"}))


class InstanceExpansionTests(unittest.TestCase):
    def test_expand_collapsed_instance_rebases_variant_to_instance_box(self) -> None:
        library = _library()
        instance = _instance(library, "5000:2")

        expanded = library.expand_instance(instance)

        assert expanded is not None
        self.assertIsInstance(expanded, FrameNode)
        assert expanded.box is not None
        self.assertEqual((expanded.box.x, expanded.box.y), (120.0, 120.0))
        self.assertEqual((expanded.box.width, expanded.box.height), (662.0, 56.0))
        # Variant paints come from the State=Default variant component.
        self.assertEqual(expanded.fills[0].hex_color, "#FFFFFF")
        self.assertTrue(expanded.corner_radii is not None and expanded.corner_radii.top_left == 8.0)

        text = expanded.find_by_id("t:title-default")
        assert text is not None and text.box is not None
        # Variant text at abs (28, 26) rebased: instance origin - variant origin (16,16) + (28,26)
        self.assertEqual((text.box.x, text.box.y), (132.0, 130.0))
        check = expanded.find_by_id("c-default")
        assert check is not None
        self.assertFalse(check.visible)

    def test_expand_with_hover_override_uses_hover_variant(self) -> None:
        library = _library()
        instance = _instance(library, "5000:2")

        expanded = library.expand_instance(instance, {"State": "Hover"})
        assert expanded is not None
        self.assertEqual(expanded.fills[0].hex_color, "#F1F1EA")
        hover_check = expanded.find_by_id("c-hover")
        assert hover_check is not None
        self.assertFalse(hover_check.visible)

    def test_expand_unresolvable_instance_returns_none(self) -> None:
        library = _library()

        self.assertIsNone(library.expand_instance(_instance(library, "5000:4")))


class MappingIntegrationTests(unittest.TestCase):
    def test_mapping_expands_collapsed_instances_through_library(self) -> None:
        document = parse_figma_document(_document())
        library = build_component_library(document)
        root = document.find_by_id("5000:1")
        assert root is not None

        mapping = map_figma_frame_to_scene(root, component_library=library)

        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        self.assertEqual(len(rounded), 2)
        task_rect = next(n for n in rounded if n.color_rgba == (255, 255, 255, 255))
        self.assertEqual((task_rect.x, task_rect.y), (20.0, 20.0))
        self.assertEqual(task_rect.radius, 8.0)
        texts = [n for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertEqual(texts[0].text, "Implement Figma doc model")
        # Unresolved instance falls back to its own paint (plain rect, no radii).
        rects = [n for n in mapping.frame.nodes if isinstance(n, RectNode)]
        self.assertTrue(any(n.color_rgba == (202, 138, 4, 255) for n in rects))

    def test_hidden_variant_layers_are_skipped(self) -> None:
        document = parse_figma_document(_document())
        library = build_component_library(document)
        root = document.find_by_id("5000:1")
        assert root is not None

        mapping = map_figma_frame_to_scene(root, component_library=library)

        # Default variant's hidden check icon does not paint.
        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        self.assertFalse(any(n.color_rgba == (72, 129, 109, 255) for n in rounded))
        self.assertEqual(mapping.stats.skipped_hidden, 1)

    def test_variant_overrides_change_rendered_state(self) -> None:
        document = parse_figma_document(_document())
        library = build_component_library(document)
        root = document.find_by_id("5000:1")
        assert root is not None

        mapping = map_figma_frame_to_scene(
            root,
            component_library=library,
            variant_overrides={"5000:2": {"State": "Click"}},
        )

        rounded = [n for n in mapping.frame.nodes if isinstance(n, RoundedRectNode)]
        self.assertTrue(any(n.color_rgba == (235, 236, 235, 255) for n in rounded))
        # Click state's check icon becomes visible and paints as a rect.
        rects = [n for n in mapping.frame.nodes if isinstance(n, RectNode)]
        self.assertTrue(any(n.color_rgba == (72, 129, 109, 255) for n in rects))
        self.assertEqual(mapping.stats.skipped_hidden, 0)

    def test_instances_with_children_are_not_expanded(self) -> None:
        document_data = _document()
        task_instance = document_data["document"]["children"][0]["children"][2]["children"][0]
        assert isinstance(task_instance, dict)
        task_instance["children"] = [
            {
                "id": "5000:9",
                "name": "inline row",
                "type": "FRAME",
                "absoluteBoundingBox": {"x": 140, "y": 128, "width": 300, "height": 40},
                "relativeTransform": [[1, 0, 20], [0, 1, 8]],
                "fills": [_solid("#bec0bf")],
                "children": [],
            }
        ]
        document = parse_figma_document(document_data)
        library = build_component_library(document)
        root = document.find_by_id("5000:1")
        assert root is not None

        mapping = map_figma_frame_to_scene(root, component_library=library)

        texts = [n.text for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        # Inline child wins over library expansion.
        self.assertNotIn("Implement Figma doc model", texts)
        rects = [n for n in mapping.frame.nodes if isinstance(n, RectNode)]
        self.assertTrue(any(n.color_rgba == (190, 192, 191, 255) for n in rects))

    def test_mapping_without_library_keeps_figma3_behavior(self) -> None:
        document = parse_figma_document(_document())
        root = document.find_by_id("5000:1")
        assert root is not None

        mapping = map_figma_frame_to_scene(root)

        texts = [n for n in mapping.frame.nodes if isinstance(n, SceneTextNode)]
        self.assertEqual(texts, [])


if __name__ == "__main__":
    unittest.main()