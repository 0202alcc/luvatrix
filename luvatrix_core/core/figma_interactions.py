"""Prototype interaction engine: Figma interactions to luvatrix input events.

Dispatches luvatrix-style input events (pointer down/up/move, key, timeout)
against the parsed document's prototype interactions so a well-prototyped
Figma screen clicks through with no app wiring:

- **Navigation**: NODE NAVIGATE changes the current screen with a back
  stack; BACK pops it; SWAP replaces without history; OVERLAY pushes an
  overlay frame; CLOSE_OVERLAY/CLOSE pops it; SCROLL_TO targets a node
  and sets the frame content offset.
- **Variants**: NODE CHANGE_TO swaps the containing instance's variant
  through the figma-4 component library. Hover-driven swaps are
  transient (reverted on MOUSE_LEAVE); click-driven swaps persist.
- **Variables**: SET_VARIABLE writes a raw variable id; CONDITIONAL
  evaluates a boolean expression against the store and dispatches the
  then/else branches. Variable-id resolution against a theme needs a
  variables snapshot with ids (the REST variables API is Enterprise-only;
  the frozen snapshot currently lacks ids — see the support matrix).
- Unsupported triggers and actions warn once per kind and no-op.

State is observable (``current_frame_id``, ``back_stack``, ``overlays``,
``instance_variants``, ``variables``, ``content_offset``) and
``render()`` maps the current screen plus overlays through the figma-5
mapping, so tests assert scene and state only.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from .figma_components import ComponentLibrary
from .figma_document import (
    ComponentNode,
    ConditionalAction,
    FigmaDocument,
    FigmaInteraction,
    FigmaNode,
    FrameNode,
    InstanceNode,
    NodeAction,
    SetVariableAction,
    UrlAction,
)
from .figma_scene import FigmaSceneMapping, map_figma_frame_to_scene
from .figma_variables import FigmaVariableError
from .scene_graph import ClearNode

__all__ = [
    "InteractionEngine",
    "InteractionEvent",
]

_TRANSIENT_TRIGGERS = frozenset({"ON_HOVER", "MOUSE_ENTER"})
_ENTER_TRIGGERS = ("MOUSE_ENTER", "ON_HOVER")


def _shift_node(node: Any, shift_x: float, shift_y: float, z_index: int) -> Any:
    """Shift a scene node onto an overlay's canvas position.

    Nodes without positional fields (e.g. ClearNode) are returned unchanged;
    render() drops the overlay's ClearNode before shifting, since keeping it
    would repaint the whole canvas and wipe the base screen underneath.
    """
    if hasattr(node, "cx"):
        return replace(node, cx=node.cx + shift_x, cy=node.cy + shift_y, z_index=z_index)
    if hasattr(node, "x"):
        return replace(node, x=node.x + shift_x, y=node.y + shift_y, z_index=z_index)
    if hasattr(node, "z_index"):
        return replace(node, z_index=z_index)
    return node


@dataclass(frozen=True)
class InteractionEvent:
    """A luvatrix input event in scene coordinates."""

    type: str  # pointer_down | pointer_up | pointer_move | key_down | timeout
    x: float = 0.0
    y: float = 0.0
    key: str | None = None


class InteractionEngine:
    """Dispatches input events against parsed prototype interactions."""

    def __init__(
        self,
        document: FigmaDocument,
        *,
        library: ComponentLibrary,
        start_frame_id: str | None = None,
        assets: Mapping[str, str] | None = None,
        variable_store: Any | None = None,
    ) -> None:
        self._document = document
        self._library = library
        self._assets = assets
        self._variable_store = variable_store
        self.current_frame_id = start_frame_id or self._default_start_frame()
        self.back_stack: tuple[str, ...] = ()
        self.overlays: tuple[str, ...] = ()
        self.variables: dict[str, Any] = {}
        self.content_offset: tuple[float, float] = (0.0, 0.0)
        self._persistent_variants: dict[str, str] = {}
        self._hover_variants: dict[str, str] = {}
        self._warned: set[str] = set()
        self._warnings: list[str] = []
        self._pressed_node_id: str | None = None
        self._hovered_node_id: str | None = None
        self._drag_fired_for: str | None = None

    # ── observable state ────────────────────────────────────────────────────

    @property
    def instance_variants(self) -> dict[str, str]:
        merged = dict(self._persistent_variants)
        merged.update(self._hover_variants)
        return merged

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(self._warnings)

    def variable_value(self, ref: str) -> Any:
        """Resolve a variable ref: runtime overrides first, then the store."""
        full_ids: tuple[str, ...] = (str(ref),)
        if self._variable_store is not None:
            full_ids = self._variable_store.normalize(str(ref)) or (str(ref),)
        for full_id in full_ids:
            if full_id in self.variables:
                return self.variables[full_id]
        if self._variable_store is None:
            raise FigmaVariableError(f"no variable store; variable `{ref}` is unresolved")
        resolved = self._variable_store.resolve(ref)
        if resolved.hex_color is not None:
            return resolved.hex_color
        return resolved.value

    # ── input dispatch ─────────────────────────────────────────────────────

    def dispatch(self, event: InteractionEvent) -> list[Any]:
        """Dispatch one input event; returns the executed actions."""
        if event.type == "pointer_move":
            return self._dispatch_move(event)
        if event.type == "pointer_down":
            return self._dispatch_down(event)
        if event.type == "pointer_up":
            return self._dispatch_up(event)
        if event.type == "key_down":
            return self._dispatch_key(event)
        if event.type == "timeout":
            return self._dispatch_timeout()
        self._warn_once(f"UNSUPPORTED_EVENT:{event.type}")
        return []

    def render(self) -> FigmaSceneMapping:
        """Map the current screen plus overlays through the figma-5 mapping."""
        frame = self._current_frame()
        overrides = self._variant_overrides()
        mapping = map_figma_frame_to_scene(
            frame,
            component_library=self._library,
            assets=self._assets,
            variant_overrides=overrides,
        )
        merged = mapping
        for overlay_id in self.overlays:
            overlay_frame = self._document.find_by_id(overlay_id)
            if overlay_frame is None or overlay_frame.box is None:
                continue
            overlay_mapping = map_figma_frame_to_scene(
                overlay_frame,
                component_library=self._library,
                assets=self._assets,
                variant_overrides=overrides,
            )
            base_z = max(
                (getattr(node, "z_index", 0) for node in merged.frame.nodes),
                default=0,
            )
            # Overlays paint at their position RELATIVE to the current frame:
            # the scene is frame-relative (the base screen is normalized to
            # the frame origin), so the shift is overlay.canvas - frame.canvas.
            shift_x = overlay_frame.box.x - frame.box.x
            shift_y = overlay_frame.box.y - frame.box.y
            # The overlay's ClearNode is dropped: compositing paints the
            # overlay on top of the base screen, it does not re-clear it.
            shifted = tuple(
                _shift_node(node, shift_x, shift_y, base_z + 1)
                for node in overlay_mapping.frame.nodes
                if not isinstance(node, ClearNode)
            )
            merged = replace(
                merged,
                frame=replace(
                    merged.frame,
                    nodes=tuple(merged.frame.nodes) + shifted,
                ),
                warnings=merged.warnings + overlay_mapping.warnings,
                text_boxes=merged.text_boxes + overlay_mapping.text_boxes,
            )
        if self.content_offset != (0.0, 0.0):
            merged = replace(
                merged,
                frame=replace(
                    merged.frame,
                    content_offset_x=self.content_offset[0],
                    content_offset_y=self.content_offset[1],
                ),
            )
        return merged

    # ── internals ──────────────────────────────────────────────────────────

    def _default_start_frame(self) -> str:
        for canvas in self._document.canvases():
            if canvas.prototype_start_node_id:
                return canvas.prototype_start_node_id
        for canvas in self._document.canvases():
            for child in canvas.child_frames():
                return child.id
        raise ValueError("document contains no screen frames to start from")

    def _current_frame(self) -> FrameNode:
        frame = self._document.find_by_id(self.current_frame_id)
        if frame is None:
            raise ValueError(f"current frame `{self.current_frame_id}` not found in document")
        if not isinstance(frame, FrameNode):
            raise ValueError(f"current frame `{self.current_frame_id}` is not a FRAME node")
        return frame

    def _dispatch_move(self, event: InteractionEvent) -> list[Any]:
        executed: list[Any] = []
        hit = self._hit(event.x, event.y)
        hit_id = hit.id if hit is not None else None
        previous_id = self._hovered_node_id
        if previous_id is not None and previous_id != hit_id:
            previous = self._document.find_by_id(previous_id)
            if previous is not None:
                executed.extend(self._fire(previous, "MOUSE_LEAVE", transient=False))
            self._hover_variants.pop(previous_id, None)
        if hit is not None and hit.id != previous_id:
            for trigger in _ENTER_TRIGGERS:
                executed.extend(self._fire(hit, trigger, transient=True))
        self._hovered_node_id = hit_id
        if self._pressed_node_id is not None and hit is not None and hit.id == self._pressed_node_id:
            if self._drag_fired_for != hit.id:
                executed.extend(self._fire(hit, "ON_DRAG", transient=False))
                self._drag_fired_for = hit.id
        return executed

    def _dispatch_down(self, event: InteractionEvent) -> list[Any]:
        hit = self._hit(event.x, event.y)
        self._pressed_node_id = hit.id if hit is not None else None
        self._drag_fired_for = None
        if hit is None:
            return []
        return self._fire(hit, "ON_PRESS", transient=False)

    def _dispatch_up(self, event: InteractionEvent) -> list[Any]:
        hit = self._hit(event.x, event.y)
        pressed = self._pressed_node_id
        self._pressed_node_id = None
        self._drag_fired_for = None
        if hit is None or pressed is None or hit.id != pressed:
            return []
        return self._fire(hit, "ON_CLICK", transient=False)

    def _dispatch_key(self, event: InteractionEvent) -> list[Any]:
        executed: list[Any] = []
        frame = self._current_frame()
        for node in frame.walk():
            if not node.interactions or not isinstance(node.visible, bool) or not node.visible:
                continue
            for interaction in node.interactions:
                if interaction.trigger.type != "ON_KEY_DOWN":
                    continue
                if interaction.trigger.key_codes and (
                    event.key is None or event.key not in interaction.trigger.key_codes
                ):
                    continue
                for action in interaction.actions:
                    result = self._execute(action, node, transient=False)
                    if result is not None:
                        executed.append(result)
        return executed

    def _dispatch_timeout(self) -> list[Any]:
        executed: list[Any] = []
        frame = self._current_frame()
        for node in frame.walk():
            if node.interactions:
                executed.extend(self._fire(node, "AFTER_TIMEOUT", transient=False))
        return executed

    def _hit(self, x: float, y: float) -> FigmaNode | None:
        """Deepest visible interactive node containing the point.

        Overlays intercept first (topmost last); with an overlay open, base
        screen nodes are not hit-testable until it closes. Points arrive in
        frame-relative scene space; overlay boxes are compared in raw canvas
        space, so the point is translated back by the current frame's origin.
        """
        frame = self._current_frame()
        frame_x = frame.box.x if frame.box is not None else 0.0
        frame_y = frame.box.y if frame.box is not None else 0.0
        for overlay_id in reversed(self.overlays):
            overlay = self._document.find_by_id(overlay_id)
            if overlay is not None and overlay.box is not None:
                # Overlay nodes paint at node.canvas - frame.canvas, so a
                # scene point hits them at canvas point + frame origin.
                hit = self._hit_frame(overlay, x + frame_x, y + frame_y, normalize=False)
                if hit is not None:
                    return hit
                return None
        if frame.box is None:
            return None
        return self._hit_frame(frame, x, y, normalize=True)

    def _hit_frame(self, frame: FigmaNode, x: float, y: float, *, normalize: bool = True) -> FigmaNode | None:
        origin_x = frame.box.x if (normalize and frame.box is not None) else 0.0
        origin_y = frame.box.y if (normalize and frame.box is not None) else 0.0
        best: tuple[int, FigmaNode] | None = None

        def consider(node: FigmaNode, depth: int) -> None:
            nonlocal best
            if not node.visible or not node.interactions or node.box is None:
                pass
            else:
                local_x = node.box.x - origin_x
                local_y = node.box.y - origin_y
                if (
                    local_x <= x <= local_x + node.box.width
                    and local_y <= y <= local_y + node.box.height
                ):
                    if best is None or depth > best[0]:
                        best = (depth, node)

        def walk(node: FigmaNode, depth: int) -> None:
            consider(node, depth)
            for child in node.children:
                walk(child, depth + 1)

        walk(frame, 0)
        return best[1] if best is not None else None

    def _fire(self, node: FigmaNode, trigger_type: str, *, transient: bool) -> list[Any]:
        executed: list[Any] = []
        for interaction in node.interactions:
            if interaction.trigger.type != trigger_type:
                continue
            for action in interaction.actions:
                result = self._execute(action, node, transient=transient)
                if result is not None:
                    executed.append(result)
        if not any(
            interaction.trigger.type == trigger_type for interaction in node.interactions
        ):
            return executed
        return executed

    def _execute(self, action: Any, source_node: FigmaNode, *, transient: bool) -> Any:
        if isinstance(action, NodeAction):
            return self._execute_node_action(action, source_node, transient=transient)
        if isinstance(action, SetVariableAction):
            variable_id = action.variable_id
            if self._variable_store is not None:
                try:
                    variable_id = self._variable_store.normalize_first(action.variable_id)
                except Exception:
                    # Unknown to the snapshot: keep the raw ref so the
                    # value still lands in a predictable place.
                    pass
            self.variables[variable_id] = action.value
            return action
        if isinstance(action, ConditionalAction):
            expression_id = action.expression_variable_id
            if expression_id and self._variable_store is not None:
                try:
                    # SET_VARIABLE writes under the store-normalized full id,
                    # so the expression must be normalized to the same space.
                    expression_id = self._variable_store.normalize_first(expression_id)
                except Exception:
                    pass
            truthy = bool(self.variables.get(expression_id or "")) if expression_id else True
            branch = action.then_actions if truthy else action.else_actions
            executed: list[Any] = []
            for branch_action in branch:
                result = self._execute(branch_action, source_node, transient=transient)
                if result is not None:
                    executed.append(result)
            return action
        if isinstance(action, UrlAction):
            self._warn_once("URL")
            return None
        self._warn_once(f"UNSUPPORTED_ACTION:{type(action).__name__}")
        return None

    def _execute_node_action(self, action: NodeAction, source_node: FigmaNode, *, transient: bool) -> Any:
        navigation = action.navigation
        if navigation == "NAVIGATE":
            if action.destination_id is None:
                self._warn_once("NAVIGATE_WITHOUT_DESTINATION")
                return None
            self.back_stack = self.back_stack + (self.current_frame_id,)
            self.current_frame_id = action.destination_id
            self.overlays = ()
            self.content_offset = (0.0, 0.0)
            return action
        if navigation == "OVERLAY":
            if action.destination_id is None:
                self._warn_once("OVERLAY_WITHOUT_DESTINATION")
                return None
            self.overlays = self.overlays + (action.destination_id,)
            return action
        if navigation == "BACK":
            if not self.back_stack:
                return None
            self.current_frame_id = self.back_stack[-1]
            self.back_stack = self.back_stack[:-1]
            self.overlays = ()
            return action
        if navigation in ("CLOSE_OVERLAY", "CLOSE"):
            if not self.overlays:
                return None
            self.overlays = self.overlays[:-1]
            return action
        if navigation == "SWAP":
            if action.destination_id is None:
                self._warn_once("SWAP_WITHOUT_DESTINATION")
                return None
            self.current_frame_id = action.destination_id
            self.overlays = ()
            return action
        if navigation == "SCROLL_TO":
            target = self._document.find_by_id(action.destination_id or "")
            frame = self._current_frame()
            if target is not None and target.box is not None and frame.box is not None:
                self.content_offset = (
                    target.box.x - frame.box.x,
                    target.box.y - frame.box.y,
                )
            return action
        if navigation == "CHANGE_TO":
            instance = self._containing_instance(source_node)
            if instance is None or action.destination_id is None:
                self._warn_once("CHANGE_TO_WITHOUT_INSTANCE")
                return None
            if transient:
                self._hover_variants[instance.id] = action.destination_id
            else:
                self._persistent_variants[instance.id] = action.destination_id
            return action
        self._warn_once(f"UNSUPPORTED_NAVIGATION:{navigation}")
        return None

    def _containing_instance(self, node: FigmaNode) -> InstanceNode | None:
        if isinstance(node, InstanceNode):
            return node
        frame = self._current_frame()
        found: InstanceNode | None = None

        def walk(current: FigmaNode, inside_instance: InstanceNode | None) -> None:
            nonlocal found
            if current.id == node.id:
                found = inside_instance
                return
            if found is not None:
                return
            nested = current if isinstance(current, InstanceNode) else inside_instance
            for child in current.children:
                walk(child, nested)

        walk(frame, None)
        return found

    def _variant_overrides(self) -> dict[str, dict[str, str]]:
        overrides: dict[str, dict[str, str]] = {}
        for instance_id, component_id in self.instance_variants.items():
            component = self._document.find_by_id(component_id)
            if isinstance(component, ComponentNode):
                overrides[instance_id] = dict(component.variant_properties)
            else:
                self._warn_once(f"CHANGE_TO_TARGET_MISSING:{component_id}")
        return overrides

    def _warn_once(self, kind: str) -> None:
        if kind in self._warned:
            return
        self._warned.add(kind)
        self._warnings.append(kind)