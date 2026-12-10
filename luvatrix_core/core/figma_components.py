"""Component instance and variant resolution for the Figma engine.

Collapses the gap between the frozen page dump (instances without
children) and the component masters: given a parsed document, a
:class:`ComponentLibrary` resolves an instance's ``componentId`` through
the document reference maps to its component set, decodes variant
properties from component names (``State=Default``,
``Type=Document, State=Hover``), selects variants by property subset
match, and expands collapsed instances into rebased synthetic subtrees
the scene mapping can paint.

Selection semantics:

- Explicit properties match by subset: every requested key/value must
  match the variant; unknown values return ``None`` (no fallback).
- Default selection prefers the component the instance actually
  references (``componentId`` names the current variant in Figma), then
  a ``State=Default`` variant, then the first variant.
- Hidden layers inside the selected variant are preserved as
  ``visible=False`` so the mapping skips them; flipping the state swaps
  which layers are hidden.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Mapping

from .figma_document import (
    Box,
    ComponentNode,
    ComponentSetNode,
    FigmaDocument,
    FigmaNode,
    FrameNode,
    InstanceNode,
    NodeKind,
)

__all__ = [
    "ComponentLibrary",
    "ComponentVariant",
    "build_component_library",
]


@dataclass(frozen=True)
class ComponentVariant:
    set_node: ComponentSetNode
    component: ComponentNode
    properties: Mapping[str, str]

    @property
    def node_id(self) -> str:
        return self.component.id

    @property
    def name(self) -> str:
        return self.component.name


class ComponentLibrary:
    """Instance -> component set -> variant resolution over one document."""

    def __init__(self, document: FigmaDocument) -> None:
        self._document = document
        self._sets: dict[str, ComponentSetNode] = {}
        for node in document.root.walk():
            if isinstance(node, ComponentSetNode):
                self._sets[node.id] = node

    @property
    def document(self) -> FigmaDocument:
        return self._document

    @property
    def component_sets(self) -> Mapping[str, ComponentSetNode]:
        return self._sets

    def component_set_for(self, instance: InstanceNode) -> ComponentSetNode | None:
        ref = self._document.components.get(instance.component_id or "")
        if ref is None or ref.component_set_id is None:
            return None
        return self._sets.get(ref.component_set_id)

    def variants_for(self, instance: InstanceNode) -> tuple[ComponentVariant, ...]:
        set_node = self.component_set_for(instance)
        if set_node is None:
            return ()
        return tuple(
            ComponentVariant(set_node=set_node, component=child, properties=child.variant_properties)
            for child in set_node.children
            if isinstance(child, ComponentNode)
        )

    def select_variant(
        self,
        instance: InstanceNode,
        properties: Mapping[str, str] | None = None,
    ) -> ComponentVariant | None:
        """Select a variant for an instance.

        With ``properties``, every requested key must match exactly and
        the first matching variant wins; no match returns ``None``.
        Without properties, prefer the variant the instance references,
        then ``State=Default``, then the first variant.
        """
        variants = self.variants_for(instance)
        if not variants:
            return None
        if properties:
            requested = dict(properties)
            for variant in variants:
                if all(variant.properties.get(key) == value for key, value in requested.items()):
                    return variant
            return None
        referenced = next(
            (variant for variant in variants if variant.component.id == instance.component_id),
            None,
        )
        if referenced is not None:
            return referenced
        default_state = next(
            (variant for variant in variants if variant.properties.get("State") == "Default"),
            None,
        )
        if default_state is not None:
            return default_state
        return variants[0]

    def expand_instance(
        self,
        instance: InstanceNode,
        properties: Mapping[str, str] | None = None,
    ) -> FrameNode | None:
        """Expand a collapsed instance into the selected variant's subtree.

        Returns a synthetic frame at the instance's box carrying the
        variant's paints and children rebased to the instance position
        (variant box origin mapped onto the instance box origin), or
        ``None`` when the instance cannot be resolved.
        """
        variant = self.select_variant(instance, properties)
        if variant is None:
            return None
        if instance.box is None or variant.component.box is None:
            return None
        offset_x = instance.box.x - variant.component.box.x
        offset_y = instance.box.y - variant.component.box.y
        component = variant.component
        return FrameNode(
            id=f"{instance.id}:expanded",
            name=component.name,
            kind=NodeKind.FRAME,
            visible=True,
            children=tuple(
                self._rebase(child, offset_x, offset_y) for child in component.children
            ),
            box=instance.box,
            relative_transform=instance.relative_transform,
            absolute_transform=instance.absolute_transform,
            fills=component.fills,
            strokes=component.strokes,
            stroke_weight=component.stroke_weight,
            stroke_align=component.stroke_align,
            effects=component.effects,
            blur_effects=component.blur_effects,
            corner_radii=component.corner_radii,
            opacity=component.opacity,
        )

    @staticmethod
    def _rebase(node: FigmaNode, offset_x: float, offset_y: float) -> FigmaNode:
        box = (
            replace(node.box, x=node.box.x + offset_x, y=node.box.y + offset_y)
            if isinstance(node.box, Box)
            else node.box
        )
        children = tuple(
            ComponentLibrary._rebase(child, offset_x, offset_y) for child in node.children
        )
        return replace(node, box=box, children=children)


def build_component_library(document: FigmaDocument) -> ComponentLibrary:
    """Index a parsed document's component sets for variant resolution."""
    return ComponentLibrary(document)