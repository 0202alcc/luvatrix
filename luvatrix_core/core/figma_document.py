"""Typed model for Figma REST-format document JSON.

Parses and validates the `GET /v1/files/:key` document payload into an
immutable typed node tree for the Figma-document-to-luvatrix rendering
engine. The model intentionally covers the reference subset used by the
engine:

- Node kinds: ``DOCUMENT``, ``CANVAS`` (with ``background`` paints),
  ``SECTION``, ``FRAME`` (plus ``GROUP``), ``TEXT``, ``INSTANCE``,
  ``COMPONENT_SET``, ``COMPONENT`` (legacy ``SYMBOL`` files alias to it),
  ``SLOT``, and vector shapes (``VECTOR``, ``RECTANGLE``, ``ELLIPSE``,
  ``LINE``, ``POLYGON``, ``STAR``, ``BOOLEAN_OPERATION``).
- Geometry: ``absoluteBoundingBox`` plus ``relativeTransform`` composed
  into an absolute transform per node.
- Paints: solid fills and strokes with alpha (8-digit hex when the
  effective alpha is below 1).
- Corner radii: uniform ``cornerRadius`` and per-corner
  ``rectangleCornerRadii`` (order: top-left, top-right, bottom-left,
  bottom-right, matching the Figma API).
- Effects: single and multi-layer ``DROP_SHADOW``/``INNER_SHADOW``;
  ``LAYER_BLUR`` parses onto ``PaintedNode.blur_effects`` so the native
  compiler path can bake blurred layers (NATIVE-05). ``BACKGROUND_BLUR``
  stays outside the subset: it blurs whatever is behind the layer,
  which no bake can reproduce, so it is skipped and reported.
- Typography: the ``style`` object of TEXT nodes (family, weight, size,
  line height, letter spacing, case, alignment).
- Document-level ``components`` and ``componentSets`` reference maps.

Malformed structure (missing ids, unknown node types, bad matrices,
out-of-range colors, duplicate ids, broken parent/child kind rules)
raises :class:`FigmaDocumentError` carrying the JSON path of the
offending node. Content that is valid Figma but outside the reference
subset (gradient/image paints, background blur effects) is skipped and
reported through ``FigmaDocument.warnings``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Iterator, Mapping

__all__ = [
    "Box",
    "BlurEffect",
    "CanvasNode",
    "ComponentNode",
    "ComponentRef",
    "ComponentSetNode",
    "ComponentSetRef",
    "ConditionalAction",
    "CornerRadii",
    "DocumentNode",
    "FigmaAction",
    "FigmaDocument",
    "FigmaDocumentError",
    "FigmaInteraction",
    "FigmaNode",
    "FrameNode",
    "InstanceNode",
    "InteractionTrigger",
    "NodeAction",
    "NodeKind",
    "PaintedNode",
    "RGBA",
    "SectionNode",
    "SetVariableAction",
    "ShadowEffect",
    "SlotNode",
    "SolidPaint",
    "TextNode",
    "Transform",
    "Typography",
    "UrlAction",
    "VectorNode",
    "parse_figma_document",
]


class FigmaDocumentError(ValueError):
    """Raised when Figma document JSON cannot be parsed or validated."""

    def __init__(self, path: str, message: str) -> None:
        self.path = path
        super().__init__(f"{path}: {message}" if path else message)


class NodeKind(StrEnum):
    DOCUMENT = "DOCUMENT"
    CANVAS = "CANVAS"
    SECTION = "SECTION"
    FRAME = "FRAME"
    GROUP = "GROUP"
    TEXT = "TEXT"
    INSTANCE = "INSTANCE"
    COMPONENT_SET = "COMPONENT_SET"
    COMPONENT = "COMPONENT"
    SLOT = "SLOT"
    VECTOR = "VECTOR"
    RECTANGLE = "RECTANGLE"
    ELLIPSE = "ELLIPSE"
    LINE = "LINE"
    POLYGON = "POLYGON"
    STAR = "STAR"
    BOOLEAN_OPERATION = "BOOLEAN_OPERATION"


_TEXT_CASES = frozenset({"UPPER", "LOWER", "TITLE", "ORIGINAL", "SMALL_CAPS", "SMALL_CAPS_FORCED"})
_TEXT_ALIGNS_HORIZONTAL = frozenset({"LEFT", "RIGHT", "CENTER", "JUSTIFIED"})
_TEXT_ALIGNS_VERTICAL = frozenset({"TOP", "BOTTOM", "CENTER"})
_TEXT_AUTO_RESIZE = frozenset({"NONE", "FIXED", "HEIGHT", "WIDTH_AND_HEIGHT"})
_STROKE_ALIGNS = frozenset({"INSIDE", "OUTSIDE", "CENTER"})
_SHADOW_KINDS = frozenset({"DROP_SHADOW", "INNER_SHADOW"})
_TRIGGER_TYPES = frozenset(
    {
        "ON_CLICK",
        "ON_HOVER",
        "ON_PRESS",
        "ON_DRAG",
        "MOUSE_ENTER",
        "MOUSE_LEAVE",
        "ON_KEY_DOWN",
        "AFTER_TIMEOUT",
    }
)
_VECTOR_KINDS = frozenset(
    {
        NodeKind.VECTOR,
        NodeKind.RECTANGLE,
        NodeKind.ELLIPSE,
        NodeKind.LINE,
        NodeKind.POLYGON,
        NodeKind.STAR,
        NodeKind.BOOLEAN_OPERATION,
    }
)


@dataclass(frozen=True)
class Transform:
    """Affine 2x3 transform in Figma matrix order.

    Maps ``(x, y)`` to ``(a*x + b*y + tx, c*x + d*y + ty)``.
    """

    a: float
    b: float
    tx: float
    c: float
    d: float
    ty: float

    @staticmethod
    def identity() -> "Transform":
        return Transform(1.0, 0.0, 0.0, 0.0, 1.0, 0.0)

    def compose(self, other: "Transform") -> "Transform":
        """Return the transform applying ``self`` after ``other``."""
        return Transform(
            a=self.a * other.a + self.b * other.c,
            b=self.a * other.b + self.b * other.d,
            tx=self.a * other.tx + self.b * other.ty + self.tx,
            c=self.c * other.a + self.d * other.c,
            d=self.c * other.b + self.d * other.d,
            ty=self.c * other.tx + self.d * other.ty + self.ty,
        )

    def translation(self) -> tuple[float, float]:
        return (self.tx, self.ty)


IDENTITY_TRANSFORM = Transform.identity()


@dataclass(frozen=True)
class Box:
    """Absolute bounding box in Figma screen coordinates."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class RGBA:
    """Color with float channels in [0, 1], matching the Figma API."""

    r: float
    g: float
    b: float
    a: float = 1.0

    @property
    def hex(self) -> str:
        return "#{:02X}{:02X}{:02X}".format(
            _channel_byte(self.r),
            _channel_byte(self.g),
            _channel_byte(self.b),
        )

    @property
    def hex_with_alpha(self) -> str:
        return "#{:02X}{:02X}{:02X}{:02X}".format(
            _channel_byte(self.r),
            _channel_byte(self.g),
            _channel_byte(self.b),
            _channel_byte(self.a),
        )


def _channel_byte(value: float) -> int:
    return max(0, min(255, int(round(value * 255.0))))


@dataclass(frozen=True)
class SolidPaint:
    """Solid paint; the effective alpha is ``opacity * color.a``."""

    color: RGBA
    opacity: float = 1.0
    visible: bool = True

    @property
    def effective_alpha(self) -> float:
        return self.color.a * self.opacity

    @property
    def hex_color(self) -> str:
        """Token-style hex: 8 digits when the effective alpha is below 1."""
        return self.color.hex if self.effective_alpha >= 1.0 else self.color.hex_with_alpha


@dataclass(frozen=True)
class ShadowEffect:
    kind: str  # DROP_SHADOW or INNER_SHADOW
    color: RGBA
    offset_x: float
    offset_y: float
    radius: float
    spread: float
    visible: bool = True

    @property
    def hex_color(self) -> str:
        return self.color.hex if self.color.a >= 1.0 else self.color.hex_with_alpha


@dataclass(frozen=True)
class BlurEffect:
    """``LAYER_BLUR`` effect: gaussian blur over the layer's own content.

    Figma applies layer blur to the whole rendered layer (paints and
    subtree), so consumers treat a blurred node as one bake-eligible
    unit rather than painting it unblurred (NATIVE-05).
    """

    radius: float
    visible: bool = True


@dataclass(frozen=True)
class CornerRadii:
    """Per-corner radii in Figma order: top-left, top-right, bottom-left, bottom-right."""

    top_left: float
    top_right: float
    bottom_left: float
    bottom_right: float

    @property
    def is_uniform(self) -> bool:
        return (
            self.top_left == self.top_right
            and self.top_right == self.bottom_left
            and self.bottom_left == self.bottom_right
        )

    @classmethod
    def uniform(cls, radius: float) -> "CornerRadii":
        return cls(radius, radius, radius, radius)


@dataclass(frozen=True)
class Typography:
    family: str = ""
    post_script_name: str | None = None
    weight: int = 400
    size: float = 16.0
    italic: bool = False
    line_height_px: float | None = None
    line_height_percent: float | None = None
    letter_spacing: float = 0.0
    text_case: str = "ORIGINAL"
    align_horizontal: str = "LEFT"
    align_vertical: str = "TOP"
    text_auto_resize: str = "NONE"


@dataclass(frozen=True)
class InteractionTrigger:
    type: str
    key_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class NodeAction:
    destination_id: str | None
    navigation: str
    transition_type: str | None = None
    duration: float | None = None


@dataclass(frozen=True)
class SetVariableAction:
    variable_id: str
    value: Any


@dataclass(frozen=True)
class ConditionalAction:
    conditional_id: str
    expression_variable_id: str | None = None
    then_actions: tuple["FigmaAction", ...] = ()
    else_actions: tuple["FigmaAction", ...] = ()


@dataclass(frozen=True)
class UrlAction:
    url: str


FigmaAction = NodeAction | SetVariableAction | ConditionalAction | UrlAction


@dataclass(frozen=True)
class FigmaInteraction:
    trigger: InteractionTrigger
    actions: tuple[FigmaAction, ...] = ()


@dataclass(frozen=True)
class ComponentRef:
    node_id: str
    key: str = ""
    name: str = ""
    description: str = ""
    component_set_id: str | None = None
    remote: bool = False


@dataclass(frozen=True)
class ComponentSetRef:
    node_id: str
    key: str = ""
    name: str = ""
    remote: bool = False


@dataclass(frozen=True)
class FigmaNode:
    """Base parsed node. All nodes are immutable and hashable."""

    id: str
    name: str
    kind: NodeKind
    visible: bool = True
    children: tuple["FigmaNode", ...] = ()
    box: Box | None = None
    relative_transform: Transform = IDENTITY_TRANSFORM
    absolute_transform: Transform = IDENTITY_TRANSFORM
    interactions: tuple[FigmaInteraction, ...] = ()

    @property
    def is_hidden(self) -> bool:
        return not self.visible

    def walk(self) -> Iterator["FigmaNode"]:
        """Pre-order traversal of this node and its descendants."""
        yield self
        for child in self.children:
            yield from child.walk()

    def find_by_id(self, node_id: str) -> "FigmaNode | None":
        for node in self.walk():
            if node.id == node_id:
                return node
        return None

    def find_by_name(self, name: str) -> "FigmaNode | None":
        for node in self.walk():
            if node.name == name:
                return node
        return None

    def find_all_by_name(self, name: str) -> tuple["FigmaNode", ...]:
        return tuple(node for node in self.walk() if node.name == name)

    def child_frames(self) -> tuple["FrameNode", ...]:
        """Direct frame children. Instances are resolved separately by the engine."""
        return tuple(child for child in self.children if isinstance(child, FrameNode))

    def descendant_frames(self) -> tuple["FrameNode", ...]:
        return tuple(
            node
            for node in self.walk()
            if node is not self and isinstance(node, FrameNode)
        )


@dataclass(frozen=True)
class PaintedNode(FigmaNode):
    """Node carrying paints: fills, strokes, shadow effects, layer blurs,
    radii, opacity."""

    fills: tuple[SolidPaint, ...] = ()
    strokes: tuple[SolidPaint, ...] = ()
    stroke_weight: float | None = None
    stroke_align: str | None = None
    effects: tuple[ShadowEffect, ...] = ()
    blur_effects: tuple[BlurEffect, ...] = ()
    corner_radii: CornerRadii | None = None
    opacity: float = 1.0


@dataclass(frozen=True)
class DocumentNode(FigmaNode):
    pass


@dataclass(frozen=True)
class CanvasNode(PaintedNode):
    """Page node; its ``background`` paints are exposed as ``fills``."""

    prototype_start_node_id: str | None = None

    @property
    def background(self) -> tuple[SolidPaint, ...]:
        return self.fills


@dataclass(frozen=True)
class SectionNode(FigmaNode):
    pass


@dataclass(frozen=True)
class FrameNode(PaintedNode):
    """Frame; also covers Figma ``GROUP`` containers (``kind`` differs)."""


@dataclass(frozen=True)
class TextNode(FigmaNode):
    characters: str = ""
    typography: Typography | None = None
    fills: tuple[SolidPaint, ...] = ()


@dataclass(frozen=True)
class InstanceNode(PaintedNode):
    component_id: str | None = None


@dataclass(frozen=True)
class ComponentSetNode(FigmaNode):
    """Component set whose children are variant components."""


@dataclass(frozen=True)
class ComponentNode(PaintedNode):
    @property
    def variant_properties(self) -> Mapping[str, str]:
        """Decode variant property values from the component name.

        Figma encodes variant properties as comma-separated ``Key=Value``
        pairs in the component name, e.g. ``Type=Document, State=Default``.
        """
        properties: dict[str, str] = {}
        for part in self.name.split(","):
            key, separator, value = part.partition("=")
            if separator and key.strip():
                properties[key.strip()] = value.strip()
        return properties


@dataclass(frozen=True)
class SlotNode(FigmaNode):
    pass


@dataclass(frozen=True)
class VectorNode(PaintedNode):
    """Vector shape; ``kind`` retains the concrete Figma shape type."""


@dataclass(frozen=True)
class FigmaDocument:
    """Parsed document root with traversal helpers and reference maps."""

    name: str | None
    root: DocumentNode
    components: Mapping[str, ComponentRef] = field(default_factory=dict)
    component_sets: Mapping[str, ComponentSetRef] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def walk(self) -> Iterator[FigmaNode]:
        return self.root.walk()

    def find_by_id(self, node_id: str) -> FigmaNode | None:
        return self.root.find_by_id(node_id)

    def find_by_name(self, name: str) -> FigmaNode | None:
        return self.root.find_by_name(name)

    def find_all_by_name(self, name: str) -> tuple[FigmaNode, ...]:
        return self.root.find_all_by_name(name)

    def canvases(self) -> tuple[CanvasNode, ...]:
        return tuple(
            child for child in self.root.children if isinstance(child, CanvasNode)
        )

    def sections(self) -> tuple[SectionNode, ...]:
        return tuple(
            node for node in self.root.walk() if isinstance(node, SectionNode)
        )


_NODE_TYPES: Mapping[str, tuple[type[FigmaNode], NodeKind]] = {
    "DOCUMENT": (DocumentNode, NodeKind.DOCUMENT),
    "CANVAS": (CanvasNode, NodeKind.CANVAS),
    "SECTION": (SectionNode, NodeKind.SECTION),
    "FRAME": (FrameNode, NodeKind.FRAME),
    "GROUP": (FrameNode, NodeKind.GROUP),
    "TEXT": (TextNode, NodeKind.TEXT),
    "INSTANCE": (InstanceNode, NodeKind.INSTANCE),
    "COMPONENT_SET": (ComponentSetNode, NodeKind.COMPONENT_SET),
    "COMPONENT": (ComponentNode, NodeKind.COMPONENT),
    "SYMBOL": (ComponentNode, NodeKind.COMPONENT),
    "SLOT": (SlotNode, NodeKind.SLOT),
    "VECTOR": (VectorNode, NodeKind.VECTOR),
    "RECTANGLE": (VectorNode, NodeKind.RECTANGLE),
    "ELLIPSE": (VectorNode, NodeKind.ELLIPSE),
    "LINE": (VectorNode, NodeKind.LINE),
    "POLYGON": (VectorNode, NodeKind.POLYGON),
    "STAR": (VectorNode, NodeKind.STAR),
    "BOOLEAN_OPERATION": (VectorNode, NodeKind.BOOLEAN_OPERATION),
}


def parse_figma_document(data: Any) -> FigmaDocument:
    """Parse and validate a Figma REST file payload into a typed tree."""
    return _Parser().parse(data)


class _Parser:
    def __init__(self) -> None:
        self._warnings: list[str] = []
        self._seen_ids: set[str] = set()
        self._conditionals: Mapping[str, Any] = {}

    def parse(self, data: Any) -> FigmaDocument:
        if not isinstance(data, Mapping):
            raise FigmaDocumentError("", "figma document must be a JSON object")
        root_data = data.get("document")
        if not isinstance(root_data, Mapping):
            raise FigmaDocumentError("document", "figma document must contain a `document` node")
        conditionals = data.get("conditionals")
        if conditionals is not None and not isinstance(conditionals, Mapping):
            raise FigmaDocumentError("conditionals", "`conditionals` must be a JSON object")
        self._conditionals = conditionals if isinstance(conditionals, Mapping) else {}
        root = self._parse_node(root_data, "document", IDENTITY_TRANSFORM)
        if root.kind is not NodeKind.DOCUMENT:
            raise FigmaDocumentError(
                "document", f"root node must have type DOCUMENT, got `{root.kind.value}`"
            )
        name = data.get("name")
        if name is not None and not isinstance(name, str):
            raise FigmaDocumentError("name", "`name` must be a string")
        components = self._parse_components(data.get("components"))
        component_sets = self._parse_component_sets(data.get("componentSets"))
        return FigmaDocument(
            name=name,
            root=root,
            components=components,
            component_sets=component_sets,
            warnings=tuple(self._warnings),
        )

    def _parse_node(
        self,
        node: Any,
        path: str,
        parent_absolute: Transform,
    ) -> FigmaNode:
        if not isinstance(node, Mapping):
            raise FigmaDocumentError(path, "node must be a JSON object")
        type_raw = node.get("type")
        if not isinstance(type_raw, str) or type_raw not in _NODE_TYPES:
            raise FigmaDocumentError(path, f"unsupported node type `{type_raw}`")
        node_class, kind = _NODE_TYPES[type_raw]

        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id:
            raise FigmaDocumentError(path, "node `id` must be a non-empty string")
        if node_id in self._seen_ids:
            raise FigmaDocumentError(path, f"duplicate node id `{node_id}`")
        self._seen_ids.add(node_id)

        name = node.get("name", "")
        if not isinstance(name, str):
            raise FigmaDocumentError(path, "node `name` must be a string")
        visible = node.get("visible", True)
        if not isinstance(visible, bool):
            raise FigmaDocumentError(path, "`visible` must be a boolean")
        box = self._parse_box(node.get("absoluteBoundingBox"), f"{path}.absoluteBoundingBox")
        relative = self._parse_transform(
            node.get("relativeTransform"), f"{path}.relativeTransform"
        )
        absolute = parent_absolute.compose(relative)

        children_data = node.get("children", [])
        if not isinstance(children_data, list):
            raise FigmaDocumentError(path, "`children` must be an array")
        children = tuple(
            self._parse_node(child, f"{path}.children[{index}]", absolute)
            for index, child in enumerate(children_data)
        )

        if kind is NodeKind.DOCUMENT and any(
            child.kind is not NodeKind.CANVAS for child in children
        ):
            raise FigmaDocumentError(path, "DOCUMENT children must be CANVAS nodes")
        if kind is NodeKind.COMPONENT_SET and any(
            child.kind is not NodeKind.COMPONENT for child in children
        ):
            raise FigmaDocumentError(path, "COMPONENT_SET children must be COMPONENT nodes")

        common: dict[str, Any] = {
            "id": node_id,
            "name": name,
            "kind": kind,
            "visible": visible,
            "children": children,
            "box": box,
            "relative_transform": relative,
            "absolute_transform": absolute,
            "interactions": self._parse_interactions(node, path),
        }
        if kind is NodeKind.CANVAS:
            start_node = node.get("prototypeStartNodeID")
            if start_node is not None and not isinstance(start_node, str):
                raise FigmaDocumentError(path, "`prototypeStartNodeID` must be a string")
            common["prototype_start_node_id"] = start_node

        if kind is NodeKind.TEXT:
            common.update(self._parse_text_payload(node, path))
        elif node_class is InstanceNode:
            common.update(self._parse_painted_payload(node, path))
            component_id = node.get("componentId")
            if not isinstance(component_id, str) or not component_id:
                raise FigmaDocumentError(path, "INSTANCE node requires a `componentId` string")
            common["component_id"] = component_id
        elif issubclass(node_class, PaintedNode):
            common.update(self._parse_painted_payload(node, path))
        return node_class(**common)

    def _parse_interactions(self, node: Mapping[str, Any], path: str) -> tuple[FigmaInteraction, ...]:
        """Parse prototype interactions and legacy reactions.

        Modern REST carries ``interactions`` (trigger + multiple actions);
        legacy payloads carry ``reactions`` (trigger + single action). Both
        normalize into the same typed shape. Unknown trigger types are kept
        raw with a warning (the runtime no-ops them); unknown action kinds
        are skipped with a warning.
        """
        raw: list[tuple[Any, Any]] = []
        interactions = node.get("interactions")
        if interactions is not None and not isinstance(interactions, list):
            raise FigmaDocumentError(path, "`interactions` must be an array")
        for interaction in interactions or []:
            if isinstance(interaction, Mapping):
                raw.append((interaction.get("trigger"), interaction.get("actions")))
        reactions = node.get("reactions")
        if reactions is not None and not isinstance(reactions, list):
            raise FigmaDocumentError(path, "`reactions` must be an array")
        for reaction in reactions or []:
            if isinstance(reaction, Mapping):
                action = reaction.get("action")
                raw.append((reaction.get("trigger"), [action] if action is not None else []))

        parsed: list[FigmaInteraction] = []
        for trigger_data, actions_data in raw:
            if not isinstance(trigger_data, Mapping):
                self._warnings.append(f"skipped interaction without a trigger at {path}")
                continue
            trigger_type = str(trigger_data.get("type") or "")
            if trigger_type and trigger_type not in _TRIGGER_TYPES:
                self._warnings.append(
                    f"unsupported interaction trigger type `{trigger_type}` at {path} (parsed, runtime no-op)"
                )
            key_codes = tuple(
                str(code) for code in trigger_data.get("keyCodes") or [] if isinstance(code, (str, int))
            )
            actions: list[FigmaAction] = []
            if actions_data is not None and not isinstance(actions_data, list):
                raise FigmaDocumentError(path, "interaction `actions` must be an array")
            for action_data in actions_data or []:
                if not isinstance(action_data, Mapping):
                    continue
                action = self._parse_action(action_data, path)
                if action is not None:
                    actions.append(action)
            parsed.append(
                FigmaInteraction(
                    trigger=InteractionTrigger(type=trigger_type, key_codes=key_codes),
                    actions=tuple(actions),
                )
            )
        return tuple(parsed)

    def _parse_action(self, action: Mapping[str, Any], path: str) -> FigmaAction | None:
        action_type = str(action.get("type") or "")
        if action_type == "NODE":
            destination = action.get("destinationId")
            if destination is not None and not isinstance(destination, str):
                raise FigmaDocumentError(path, "NODE action `destinationId` must be a string or null")
            navigation = str(action.get("navigation") or "NAVIGATE")
            transition = action.get("transition")
            transition_type: str | None = None
            duration: float | None = None
            if isinstance(transition, Mapping):
                if transition.get("type") is not None:
                    transition_type = str(transition["type"])
                if isinstance(transition.get("duration"), (int, float)):
                    duration = float(transition["duration"])
            return NodeAction(
                destination_id=destination,
                navigation=navigation,
                transition_type=transition_type,
                duration=duration,
            )
        if action_type == "SET_VARIABLE":
            variable_id = action.get("variableId")
            if not isinstance(variable_id, str) or not variable_id:
                raise FigmaDocumentError(path, "SET_VARIABLE action requires a `variableId` string")
            return SetVariableAction(variable_id=variable_id, value=action.get("variableValue"))
        if action_type == "CONDITIONAL":
            conditional_id = action.get("conditionalId")
            if not isinstance(conditional_id, str) or not conditional_id:
                raise FigmaDocumentError(path, "CONDITIONAL action requires a `conditionalId` string")
            block = self._conditionals.get(conditional_id)
            expression_variable_id: str | None = None
            then_actions: list[FigmaAction] = []
            else_actions: list[FigmaAction] = []
            if isinstance(block, Mapping):
                expression = block.get("expression")
                if isinstance(expression, Mapping) and isinstance(expression.get("variableId"), str):
                    expression_variable_id = expression["variableId"]
                for branch_key, target in (("actionA", then_actions), ("actionB", else_actions)):
                    branch = block.get(branch_key)
                    branch_items = branch if isinstance(branch, list) else [branch] if branch else []
                    for branch_action in branch_items:
                        if isinstance(branch_action, Mapping):
                            parsed_branch = self._parse_action(branch_action, path)
                            if parsed_branch is not None:
                                target.append(parsed_branch)
            else:
                self._warnings.append(
                    f"unresolved conditional `{conditional_id}` at {path}; actions will no-op"
                )
            return ConditionalAction(
                conditional_id=conditional_id,
                expression_variable_id=expression_variable_id,
                then_actions=tuple(then_actions),
                else_actions=tuple(else_actions),
            )
        if action_type in ("URL", "OPEN_URL"):
            url = action.get("url")
            if not isinstance(url, str) or not url:
                raise FigmaDocumentError(path, f"{action_type} action requires a `url` string")
            if action_type == "OPEN_URL":
                self._warnings.append(f"legacy {action_type} action parsed as URL at {path}")
            return UrlAction(url=url)
        self._warnings.append(
            f"unsupported interaction action type `{action_type}` at {path} (skipped)"
        )
        return None

    def _parse_text_payload(self, node: Mapping[str, Any], path: str) -> dict[str, Any]:
        characters = node.get("characters")
        if not isinstance(characters, str):
            raise FigmaDocumentError(path, "TEXT node requires a `characters` string")
        return {
            "characters": characters,
            "typography": self._parse_style(node.get("style"), f"{path}.style"),
            "fills": self._parse_paints(node.get("fills"), f"{path}.fills"),
        }

    def _parse_painted_payload(self, node: Mapping[str, Any], path: str) -> dict[str, Any]:
        paints_field = "background" if node.get("type") == "CANVAS" else "fills"
        stroke_weight = self._optional_number(node.get("strokeWeight"), path, "strokeWeight")
        stroke_align = node.get("strokeAlign")
        if stroke_align is not None:
            if not isinstance(stroke_align, str) or stroke_align not in _STROKE_ALIGNS:
                raise FigmaDocumentError(
                    path, f"`strokeAlign` must be one of {sorted(_STROKE_ALIGNS)}"
                )
        opacity = self._optional_number(node.get("opacity"), path, "opacity")
        if opacity is not None and not 0.0 <= opacity <= 1.0:
            raise FigmaDocumentError(path, "`opacity` must be in [0, 1]")
        shadows, blurs = self._parse_effects(node.get("effects"), f"{path}.effects")
        return {
            "fills": self._parse_paints(node.get(paints_field), f"{path}.{paints_field}"),
            "strokes": self._parse_paints(node.get("strokes"), f"{path}.strokes"),
            "stroke_weight": stroke_weight,
            "stroke_align": stroke_align,
            "effects": shadows,
            "blur_effects": blurs,
            "corner_radii": self._parse_corner_radii(node, path),
            "opacity": opacity if opacity is not None else 1.0,
        }

    def _parse_box(self, value: Any, path: str) -> Box | None:
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise FigmaDocumentError(path, "absoluteBoundingBox must be a JSON object")
        x = self._required_number(value.get("x"), path, "x")
        y = self._required_number(value.get("y"), path, "y")
        width = self._required_number(value.get("width"), path, "width")
        height = self._required_number(value.get("height"), path, "height")
        if width < 0:
            raise FigmaDocumentError(path, "`width` must be a non-negative number")
        if height < 0:
            raise FigmaDocumentError(path, "`height` must be a non-negative number")
        return Box(x=x, y=y, width=width, height=height)

    def _parse_transform(self, value: Any, path: str) -> Transform:
        if value is None:
            return IDENTITY_TRANSFORM
        if (
            not isinstance(value, list)
            or len(value) != 2
            or not all(isinstance(row, list) and len(row) == 3 for row in value)
        ):
            raise FigmaDocumentError(path, "`relativeTransform` must be a 2x3 numeric matrix")
        flat = [self._required_number(cell, path, "relativeTransform") for row in value for cell in row]
        return Transform(
            a=flat[0], b=flat[1], tx=flat[2], c=flat[3], d=flat[4], ty=flat[5]
        )

    def _parse_paints(self, value: Any, path: str) -> tuple[SolidPaint, ...]:
        if value is None:
            return ()
        if not isinstance(value, list):
            raise FigmaDocumentError(path, "paint list must be an array")
        paints: list[SolidPaint] = []
        for index, paint in enumerate(value):
            paint_path = f"{path}[{index}]"
            if not isinstance(paint, Mapping):
                raise FigmaDocumentError(paint_path, "paint must be a JSON object")
            paint_type = paint.get("type")
            if paint_type == "SOLID":
                paints.append(self._parse_solid(paint, paint_path))
            elif isinstance(paint_type, str):
                self._warnings.append(
                    f"skipped unsupported paint type `{paint_type}` at {paint_path}"
                )
            else:
                raise FigmaDocumentError(paint_path, "paint `type` must be a string")
        return tuple(paints)

    def _parse_solid(self, paint: Mapping[str, Any], path: str) -> SolidPaint:
        opacity = self._optional_number(paint.get("opacity"), path, "opacity")
        if opacity is not None and not 0.0 <= opacity <= 1.0:
            raise FigmaDocumentError(path, "paint `opacity` must be in [0, 1]")
        visible = paint.get("visible", True)
        if not isinstance(visible, bool):
            raise FigmaDocumentError(path, "paint `visible` must be a boolean")
        return SolidPaint(
            color=self._parse_rgba(paint.get("color"), f"{path}.color"),
            opacity=opacity if opacity is not None else 1.0,
            visible=visible,
        )

    def _parse_rgba(self, value: Any, path: str) -> RGBA:
        if not isinstance(value, Mapping):
            raise FigmaDocumentError(path, "`color` must be an object with r/g/b channels")
        channels = {}
        for channel in ("r", "g", "b"):
            raw = value.get(channel)
            if (
                isinstance(raw, bool)
                or not isinstance(raw, (int, float))
                or not math.isfinite(raw)
                or not 0.0 <= raw <= 1.0
            ):
                raise FigmaDocumentError(
                    path, f"`color.{channel}` must be a number in [0, 1]"
                )
            channels[channel] = float(raw)
        alpha_raw = value.get("a", 1.0)
        if (
            isinstance(alpha_raw, bool)
            or not isinstance(alpha_raw, (int, float))
            or not math.isfinite(alpha_raw)
            or not 0.0 <= alpha_raw <= 1.0
        ):
            raise FigmaDocumentError(path, "`color.a` must be a number in [0, 1]")
        return RGBA(
            r=channels["r"],
            g=channels["g"],
            b=channels["b"],
            a=float(alpha_raw),
        )

    def _parse_effects(self, value: Any, path: str) -> tuple[tuple[ShadowEffect, ...], tuple[BlurEffect, ...]]:
        if value is None:
            return ((), ())
        if not isinstance(value, list):
            raise FigmaDocumentError(path, "effects must be an array")
        shadows: list[ShadowEffect] = []
        blurs: list[BlurEffect] = []
        for index, effect in enumerate(value):
            effect_path = f"{path}[{index}]"
            if not isinstance(effect, Mapping):
                raise FigmaDocumentError(effect_path, "effect must be a JSON object")
            effect_type = effect.get("type")
            if effect_type == "LAYER_BLUR":
                blurs.append(self._parse_blur_effect(effect, effect_path))
                continue
            if effect_type not in _SHADOW_KINDS:
                if isinstance(effect_type, str):
                    self._warnings.append(
                        f"skipped unsupported effect type `{effect_type}` at {effect_path}"
                    )
                    continue
                raise FigmaDocumentError(effect_path, "effect `type` must be a string")
            shadows.append(self._parse_shadow_effect(effect, effect_path, str(effect_type)))
        return (tuple(shadows), tuple(blurs))

    def _parse_blur_effect(self, effect: Mapping[str, Any], path: str) -> BlurEffect:
        radius = self._required_number(effect.get("radius", 0), path, "radius")
        if radius < 0:
            raise FigmaDocumentError(path, "effect `radius` must be non-negative")
        visible = effect.get("visible", True)
        if not isinstance(visible, bool):
            raise FigmaDocumentError(path, "effect `visible` must be a boolean")
        return BlurEffect(radius=radius, visible=visible)

    def _parse_shadow_effect(self, effect: Mapping[str, Any], path: str, kind: str) -> ShadowEffect:
        offset = effect.get("offset")
        if offset is None:
            offset_x = offset_y = 0.0
        elif isinstance(offset, Mapping):
            offset_x = self._required_number(offset.get("x", 0), path, "offset.x")
            offset_y = self._required_number(offset.get("y", 0), path, "offset.y")
        else:
            raise FigmaDocumentError(path, "effect `offset` must be a JSON object")
        radius = self._required_number(effect.get("radius", 0), path, "radius")
        if radius < 0:
            raise FigmaDocumentError(path, "effect `radius` must be non-negative")
        spread = self._required_number(effect.get("spread", 0), path, "spread")
        visible = effect.get("visible", True)
        if not isinstance(visible, bool):
            raise FigmaDocumentError(path, "effect `visible` must be a boolean")
        return ShadowEffect(
            kind=kind,
            color=self._parse_rgba(effect.get("color"), f"{path}.color"),
            offset_x=offset_x,
            offset_y=offset_y,
            radius=radius,
            spread=spread,
            visible=visible,
        )

    def _parse_corner_radii(self, node: Mapping[str, Any], path: str) -> CornerRadii | None:
        per_corner = node.get("rectangleCornerRadii")
        if per_corner is not None:
            if not isinstance(per_corner, list) or len(per_corner) != 4:
                raise FigmaDocumentError(
                    path, "`rectangleCornerRadii` must be an array of four numbers"
                )
            radii = [
                self._required_number(value, path, "rectangleCornerRadii")
                for value in per_corner
            ]
            if any(radius < 0 for radius in radii):
                raise FigmaDocumentError(
                    path, "`rectangleCornerRadii` values must be non-negative"
                )
            return CornerRadii(
                top_left=radii[0],
                top_right=radii[1],
                bottom_left=radii[2],
                bottom_right=radii[3],
            )
        uniform = self._optional_number(node.get("cornerRadius"), path, "cornerRadius")
        if uniform is None:
            return None
        if uniform < 0:
            raise FigmaDocumentError(path, "`cornerRadius` must be non-negative")
        return CornerRadii.uniform(uniform)

    def _parse_style(self, value: Any, path: str) -> Typography:
        if value is None:
            return Typography()
        if not isinstance(value, Mapping):
            raise FigmaDocumentError(path, "text style must be a JSON object")
        family = value.get("fontFamily", "")
        if not isinstance(family, str):
            raise FigmaDocumentError(path, "`fontFamily` must be a string")
        post_script_name = value.get("fontPostScriptName")
        if post_script_name is not None and not isinstance(post_script_name, str):
            raise FigmaDocumentError(path, "`fontPostScriptName` must be a string")
        weight_raw = self._optional_number(value.get("fontWeight"), path, "fontWeight")
        weight = 400 if weight_raw is None else int(round(weight_raw))
        size = self._optional_number(value.get("fontSize"), path, "fontSize")
        if size is not None and size <= 0:
            raise FigmaDocumentError(path, "`fontSize` must be a positive number")
        line_height_px = self._optional_number(value.get("lineHeightPx"), path, "lineHeightPx")
        line_height_percent = self._optional_number(
            value.get("lineHeightPercentFontSize", value.get("lineHeightPercent")),
            path,
            "lineHeightPercentFontSize",
        )
        italic = value.get("italic", False)
        if not isinstance(italic, bool):
            raise FigmaDocumentError(path, "`italic` must be a boolean")
        return Typography(
            family=family,
            post_script_name=post_script_name,
            weight=weight,
            size=size if size is not None else 16.0,
            italic=italic,
            line_height_px=line_height_px,
            line_height_percent=line_height_percent,
            letter_spacing=self._optional_number(
                value.get("letterSpacing"), path, "letterSpacing"
            )
            or 0.0,
            text_case=self._parse_enum(
                value.get("textCase"), path, "textCase", _TEXT_CASES, "ORIGINAL"
            ),
            align_horizontal=self._parse_enum(
                value.get("textAlignHorizontal"),
                path,
                "textAlignHorizontal",
                _TEXT_ALIGNS_HORIZONTAL,
                "LEFT",
            ),
            align_vertical=self._parse_enum(
                value.get("textAlignVertical"),
                path,
                "textAlignVertical",
                _TEXT_ALIGNS_VERTICAL,
                "TOP",
            ),
            text_auto_resize=self._parse_enum(
                value.get("textAutoResize"),
                path,
                "textAutoResize",
                _TEXT_AUTO_RESIZE,
                "NONE",
            ),
        )

    def _parse_enum(
        self,
        value: Any,
        path: str,
        field_name: str,
        allowed: frozenset[str],
        default: str,
    ) -> str:
        if value is None:
            return default
        if not isinstance(value, str) or value not in allowed:
            raise FigmaDocumentError(
                path, f"`{field_name}` must be one of {sorted(allowed)}"
            )
        return value

    def _parse_components(self, value: Any) -> dict[str, ComponentRef]:
        return self._parse_ref_map(
            value,
            "components",
            lambda node_id, entry: ComponentRef(
                node_id=node_id,
                key=str(entry.get("key", "")),
                name=str(entry.get("name", "")),
                description=str(entry.get("description", "")),
                component_set_id=entry.get("componentSetId"),
                remote=bool(entry.get("remote", False)),
            ),
        )

    def _parse_component_sets(self, value: Any) -> dict[str, ComponentSetRef]:
        return self._parse_ref_map(
            value,
            "componentSets",
            lambda node_id, entry: ComponentSetRef(
                node_id=node_id,
                key=str(entry.get("key", "")),
                name=str(entry.get("name", "")),
                remote=bool(entry.get("remote", False)),
            ),
        )

    def _parse_ref_map(self, value: Any, field_name: str, build) -> dict:
        if value is None:
            return {}
        if not isinstance(value, Mapping):
            raise FigmaDocumentError(field_name, f"`{field_name}` must be a JSON object")
        refs = {}
        for node_id, entry in value.items():
            if not isinstance(node_id, str) or not isinstance(entry, Mapping):
                raise FigmaDocumentError(
                    f"{field_name}.{node_id}", f"`{field_name}` entries must be objects"
                )
            refs[node_id] = build(node_id, entry)
        return refs

    def _required_number(self, value: Any, path: str, field_name: str) -> float:
        number = self._coerce_number(value, path, field_name)
        if number is None:
            raise FigmaDocumentError(path, f"`{field_name}` must be a finite number")
        return number

    def _optional_number(self, value: Any, path: str, field_name: str) -> float | None:
        if value is None:
            return None
        number = self._coerce_number(value, path, field_name)
        if number is None:
            raise FigmaDocumentError(path, f"`{field_name}` must be a finite number")
        return number

    @staticmethod
    def _coerce_number(value: Any, path: str, field_name: str) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not math.isfinite(value):
            raise FigmaDocumentError(path, f"`{field_name}` must be a finite number")
        return float(value)