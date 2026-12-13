"""Slot and data binding for the Figma engine.

Conventions (documented in-repo in ``docs/figma_binding_conventions.md``):

- **Repeat templates**: a frame or slot whose children are all instances
  of one component set is a live-data list region. The first row is the
  template; the vertical pitch derives from the first two dump rows.
- **Records**: each bound record is a mapping. ``"properties"`` selects
  the variant (figma-4 subset match); ``"data"`` (or every non-reserved
  key) binds text by node name; a flat record is pure text data.
- **Text-by-name**: TEXT nodes bind record fields when the node's name
  equals the field key (e.g. ``title``).
- **Slots**: slot nodes are live-data regions and follow the same
  repeat/binding conventions keyed by slot node id.
- **Fallbacks**: unbound regions keep their template rows; an empty
  record list clears the region; regions without instance rows ignore
  the binding.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping, Sequence

from .figma_components import ComponentLibrary
from .figma_document import (
    ComponentSetNode,
    FigmaNode,
    InstanceNode,
    TextNode as FigmaDocumentTextNode,
)

__all__ = [
    "RepeatTemplate",
    "apply_text_bindings",
    "bind_repeat_region",
    "find_repeat_templates",
]

_RESERVED_RECORD_KEYS = frozenset({"properties", "data"})


@dataclass(frozen=True)
class RepeatTemplate:
    region: FigmaNode
    rows: tuple[InstanceNode, ...]
    component_set: ComponentSetNode

    @property
    def template_row(self) -> InstanceNode:
        return self.rows[0]

    @property
    def pitch(self) -> float:
        """Vertical distance between rows: the dump's row delta, else row height."""
        if len(self.rows) >= 2 and self.rows[0].box is not None and self.rows[1].box is not None:
            return float(self.rows[1].box.y - self.rows[0].box.y)
        if self.rows[0].box is not None:
            return float(self.rows[0].box.height)
        return 0.0


def find_repeat_templates(root: FigmaNode, library: ComponentLibrary) -> tuple[RepeatTemplate, ...]:
    """Find homogeneous instance-sequence regions under ``root``.

    A region qualifies when every child is an instance resolving to the
    same component set (pure list container). Mixed frames are skipped.
    """
    templates: list[RepeatTemplate] = []
    for node in root.walk():
        if not node.children:
            continue
        instance_children = [child for child in node.children if isinstance(child, InstanceNode)]
        if not instance_children or len(instance_children) != len(node.children):
            continue
        set_ids: set[str] = set()
        resolved: ComponentSetNode | None = None
        for child in instance_children:
            set_node = library.component_set_for(child)
            if set_node is None:
                resolved = None
                break
            set_ids.add(set_node.id)
            resolved = set_node
        if resolved is None or len(set_ids) != 1:
            continue
        templates.append(
            RepeatTemplate(region=node, rows=tuple(instance_children), component_set=resolved)
        )
    return tuple(templates)


def apply_text_bindings(node: FigmaNode, data: Mapping[str, Any]) -> FigmaNode:
    """Replace TEXT node characters where the node name equals a data key.

    Returns a new subtree; the parsed document stays untouched.
    """
    if not data:
        return node
    bound = node
    if isinstance(node, FigmaDocumentTextNode) and node.name in data:
        bound = replace(node, characters=str(data[node.name]))
    children = tuple(apply_text_bindings(child, data) for child in node.children)
    if children != bound.children:
        bound = replace(bound, children=children)
    return bound


def bind_repeat_region(
    region: FigmaNode,
    records: Sequence[Mapping[str, Any]],
    library: ComponentLibrary,
) -> tuple[FigmaNode, ...] | None:
    """Expand ``records`` into bound rows for a repeat region.

    Returns one expanded, text-bound synthetic row frame per record,
    stacked at the template pitch. An empty record list returns ``()``
    (the region renders no rows). ``None`` means the region is not a
    repeat region (no instance rows); callers fall back to normal
    traversal.
    """
    rows = [child for child in region.children if isinstance(child, InstanceNode)]
    if not rows:
        return None
    template = rows[0]
    if template.box is None:
        return None
    if len(rows) >= 2 and rows[1].box is not None:
        pitch = float(rows[1].box.y - template.box.y)
    else:
        pitch = float(template.box.height)

    bound_rows: list[FigmaNode] = []
    for index, record in enumerate(records):
        if isinstance(record, Mapping):
            properties = record.get("properties")
            data = record.get("data")
            if data is None:
                data = {key: value for key, value in record.items() if key not in _RESERVED_RECORD_KEYS}
        else:
            properties = None
            data = None
        clone = replace(
            template,
            id=f"{template.id}:row{index}",
            box=replace(template.box, y=template.box.y + index * pitch),
        )
        expanded = library.expand_instance(clone, properties)
        if expanded is None:
            continue
        if data:
            expanded = apply_text_bindings(expanded, data)
        bound_rows.append(expanded)
    return tuple(bound_rows)