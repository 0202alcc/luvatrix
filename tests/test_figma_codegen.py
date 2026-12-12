"""Figma native codegen backend tests (NATIVE-03, extended by NATIVE-04).

The codegen backend deterministically compiles the #400 typed doc model
into a native Luvatrix app module + component tree (decision D4: the
generated app lives at ``examples/assistant_native``; layout is
baked-absolute per D5; constraints are absolute per D8; interactions are
hover/click variant flips per D7). The contracts pinned here:

- **Visit-order contract**: the emitted builder calls replay exactly the
  draw stream ``draw_figma_scene`` produces for the same frame — same
  methods, same parameters, same order — through the core SceneFrame
  paint surface (the NATIVE-01 targets: ``image``/``shadow``/extended
  ``text``). ``z_index`` is normalized on both sides: the mapping assigns
  the strictly increasing submission sequence and the scene graph's
  stable sort preserves submission order for ties, so the generated code
  submits paints in the identical order without carrying z literals.
- **Regeneration safety**: compiling the fixture twice is byte-identical
  (hash golden), the committed ``examples/assistant_native`` tree IS the
  regeneration golden, and the writer's output allowlist lets the
  compiler write only under ``generated/`` plus ``app.toml`` — hand files
  (``app_main.py`` and siblings) are never touched, and stale files
  under ``generated/`` are pruned.
- **Anchors**: every generated builder is keyed to its Figma node id;
  screens and components carry node-id anchor comments and registries.
- **Seams**: variant flips (D7) compile to a literal flip table; repeat
  regions compile to #409-shaped binding seam data; assets are
  referenced, never inlined; fonts never enter the repo (D3).
- **Layout baking (NATIVE-04)**: auto-layout frames bake the
  REST-resolved ``absoluteBoundingBox`` values verbatim (D5 — Figma
  resolves auto-layout server-side, the emitter does not re-derive it);
  constraint-carrying frames bake absolute per D8; auto-width text
  carries its measured box (the #411 ``textAutoResize`` rule).
- **Fallback bake list (NATIVE-04)**: every vector the mapping would
  warn+skip and the icon manifest does not carry gets a deterministic
  baked-asset assignment (``BAKE_ASSETS``) and paints as an image draw;
  hidden subtrees never get bake assets.
- **No runtime doc-model dependency**: the emitted app imports nothing
  outside its own ``generated`` package — no figma modules, no
  eval/exec/dynamic imports, no secrets.
- **Scene-format output (RUST-09)**: ``compile_figma_app(emit_scene=True)``
  adds the scene bundle under ``generated/`` — ``scene.json`` (scene v0,
  byte-equal node stream to the mapping oracle the builders replay),
  ``prototype.json`` (the RUST-06 ``ScenePrototype`` wire shape: frame
  graph with canvas-coordinate hit nodes, interaction entries, conditional
  rules, variant groups and selections), and ``scene-assets.json`` (the
  id-referencing asset manifest — payloads never inlined, fonts never
  committed per D3). The committed example tree carries all three; the
  emitted prototype replays the interaction goldens on the Rust
  interpreter (``rust/luvatrix-runtime/tests/emitted_prototype.rs``) and
  the emitted scene presents through the PyO3 bridge.

The fixture is hand-derived from the frozen Assistant mobile page
inventory (REST-shaped slice of frame 6492:42089 @390x844), in the same
style as the other figma chain fixtures.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any

from luvatrix.app import App, validate_app_install
from luvatrix_core.core.app_runtime import AppRuntime
from luvatrix_core.core.figma_codegen import (
    FigmaCodegenError,
    GeneratedApp,
    compile_figma_app,
    write_generated_app,
)
from luvatrix_core.core.figma_components import build_component_library
from luvatrix_core.core.figma_document import parse_figma_document
from luvatrix_core.core.figma_scene import (
    FigmaSceneStats,
    draw_figma_scene,
    map_figma_frame_to_scene,
    plan_figma_frame,
)
from luvatrix_core.core.hdi_thread import HDIThread
from luvatrix_core.core.scene_graph import (
    ClearNode,
    SceneGraphBuffer,
    TextNode as SceneTextNode,
)
from luvatrix_core.core.sensor_manager import SensorManagerThread
from luvatrix_core.core.window_matrix import WindowMatrix

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "examples" / "assistant_native"

FIXTURE_APP_ID = "examples.assistant_native"
FIXTURE_FRAME_ID = "6492:42089"
FIXTURE_TITLE = "Assistant (mobile)"
FIXTURE_ASSETS = {"6492:42140": "assets/icons/list-checks.svg"}

# The NATIVE-04 fallback bake list for the fixture: the unmanifested
# vector (`6492:42190`) is the mapping's warn+skip set, so the codegen
# must assign it a deterministic baked asset (SVG-first, matching the
# #411 asset id conventions) and paint it as an image draw. Pinned as
# the expected value; `compute_bake_assets` must return exactly this.
FIXTURE_BAKE_ASSETS = {"6492:42190": "assets/baked/unmanifested_logo-6492_42190.svg"}


def _effective_assets() -> dict[str, str]:
    """Manifest + baked fallback assets: what the emitted app may draw.

    The runtime mapping oracle must draw with the same enriched set the
    codegen plans with, so the visit-order contract stays an equality.
    """
    return {**FIXTURE_ASSETS, **FIXTURE_BAKE_ASSETS}


# The compiler's full file set: everything lives under generated/ plus the
# app.toml manifest. This exact set is the committed regeneration golden.
GENERATED_FILES = (
    "app.toml",
    "generated/__init__.py",
    "generated/assets.py",
    "generated/bindings.py",
    "generated/components.py",
    "generated/interactions.py",
    "generated/prototype.json",
    "generated/scene-assets.json",
    "generated/scene.json",
    "generated/screens.py",
    "generated/tokens.py",
)
GENERATED_PACKAGE_FILES = tuple(path for path in GENERATED_FILES if path.endswith(".py"))
PYTHON_APP_FILES = tuple(path for path in GENERATED_FILES if not path.endswith(".json"))

# Regeneration hash golden for the fixture (byte-identical generated/).
# Pinned when the implementation landed; update it only alongside an
# intentional fixture or emitter change (the NATIVE-04 bake + fixture
# extension re-pinned it; the RUST-09 scene bundle re-pinned it again).
GOLDEN_DIGEST = "SHA256:1fb724a18dcd8974ff32fdfbad19ce48594de51490bd66b077ca3efe1f64d7e2"


_BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".ttf", ".otf", ".woff", ".woff2", ".ttc"}


# ── fixture document (REST-shaped mobile slice, hand-derived) ─────────────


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


def _text_style(
    weight: int,
    size: float,
    line_height: float | None,
    letter_spacing: float = 0.0,
    align_horizontal: str = "LEFT",
    align_vertical: str = "CENTER",
    auto_resize: str | None = None,
) -> dict[str, object]:
    style: dict[str, object] = {
        "fontFamily": "Switzer",
        "fontWeight": weight,
        "fontSize": size,
        "letterSpacing": letter_spacing,
        "textAlignHorizontal": align_horizontal,
        "textAlignVertical": align_vertical,
        "textCase": "ORIGINAL",
    }
    if line_height is not None:
        style["lineHeightPx"] = line_height
    if auto_resize is not None:
        style["textAutoResize"] = auto_resize
    return style


def _box(x: float, y: float, width: float, height: float) -> dict[str, object]:
    return {"x": x, "y": y, "width": width, "height": height}


def _node(
    node_id: str,
    name: str,
    kind: str,
    x: float,
    y: float,
    w: float,
    h: float,
    **extra: Any,
) -> dict[str, object]:
    node: dict[str, object] = {
        "id": node_id,
        "name": name,
        "type": kind,
        "absoluteBoundingBox": _box(x, y, w, h),
        "relativeTransform": [[1, 0, x], [0, 1, y]],
    }
    node.update(extra)
    return node


def _change_to(destination: str) -> dict[str, object]:
    return {"type": "NODE", "destinationId": destination, "navigation": "CHANGE_TO", "transition": None}


def _interaction(trigger: str, *actions: dict[str, object]) -> dict[str, object]:
    return {"trigger": {"type": trigger}, "actions": list(actions)}


def _key_interaction(key: str, *actions: dict[str, object]) -> dict[str, object]:
    return {"trigger": {"type": "ON_KEY_DOWN", "keyCodes": [key]}, "actions": list(actions)}


def _node_action(
    navigation: str,
    destination: str | None = None,
    transition: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "type": "NODE",
        "navigation": navigation,
        "destinationId": destination,
        "transition": transition,
    }


def _fixture_document() -> dict[str, object]:
    """REST-shaped slice of the Assistant mobile frame 6492:42089 @390x844.

    Exercises every emission surface: solid fills, rounded fills with
    uniform and non-uniform radii, multi-layer drop shadows, Switzer
    typography (auto-width and wrapped), ellipses, a manifest-referenced
    vector icon, an unmanifested vector (warn+skip → the NATIVE-04 baked
    fallback), a hidden subtree, a collapsed instance with D7 hover/click
    variant flips, a three-row repeat region, an auto-layout frame whose
    children carry REST-resolved absolute boxes (D5: baked verbatim),
    a constraint-carrying child (D8: baked absolute), and out-of-scope
    interactions (ON_PRESS CHANGE_TO and an ON_CLICK URL) that must stay
    outside the flip table.

    RUST-09 extends the same fixture with the full engine-scope prototype
    surface the scene-format emitter transcribes: a detail frame with a
    BACK navigation, an overlay frame with CLOSE_OVERLAY, ON_CLICK
    NAVIGATE/OVERLAY actions on main-frame nodes, an ON_KEY_DOWN
    CHANGE_TO with key codes on the composer, and a SET_VARIABLE +
    CONDITIONAL pair against a document-level conditionals block — none
    of which enter the D7 codegen flip table, so the Python app output
    stays byte-identical.
    """

    composer_variants = [
        _node(
            "6492:5010",
            "State=Default",
            "COMPONENT",
            1000,
            0,
            36,
            36,
            fills=[_solid("#ffffff")],
            cornerRadius=18,
            children=[
                _node("6492:5013", "icon glyph", "RECTANGLE", 1012, 12, 12, 12, fills=[_solid("#262b27")]),
            ],
        ),
        _node(
            "6492:5011",
            "State=Hover",
            "COMPONENT",
            1000,
            40,
            36,
            36,
            fills=[_solid("#f1f1ea")],
            cornerRadius=18,
            children=[
                _node("6492:5014", "icon glyph", "RECTANGLE", 1012, 52, 12, 12, fills=[_solid("#262b27")]),
            ],
        ),
        _node(
            "6492:5012",
            "State=Active",
            "COMPONENT",
            1000,
            80,
            36,
            36,
            fills=[_solid("#ebeceb")],
            cornerRadius=18,
            children=[
                _node("6492:5015", "icon glyph", "RECTANGLE", 1012, 92, 12, 12, fills=[_solid("#262b27")]),
            ],
        ),
    ]
    row_variant = _node(
        "6492:6010",
        "Type=Message, State=Default",
        "COMPONENT",
        1000,
        200,
        366,
        56,
        fills=[_solid("#ffffff")],
        cornerRadius=8,
        children=[
            _node(
                "6492:6011",
                "title",
                "TEXT",
                1012,
                210,
                320,
                20,
                characters="Design review notes",
                style=_text_style(500, 12, 20),
                fills=[_solid("#262b27")],
            ),
            _node(
                "6492:6012",
                "meta",
                "TEXT",
                1012,
                230,
                320,
                16,
                characters="2m ago",
                style=_text_style(400, 10, 16),
                fills=[_solid("#2e343099")],
            ),
        ],
    )
    return {
        "name": "Nomic Platform v3 (codegen fixture)",
        "document": {
            "id": "0:0",
            "name": "Document",
            "type": "DOCUMENT",
            "children": [
                {
                    "id": "6492:42085",
                    "name": "- Assistant",
                    "type": "CANVAS",
                    "background": [_solid("#fafaf9")],
                    "prototypeStartNodeID": FIXTURE_FRAME_ID,
                    "children": [
                        _node(
                            "6492:5001",
                            "composer action",
                            "COMPONENT_SET",
                            1000,
                            0,
                            700,
                            120,
                            children=composer_variants,
                        ),
                        _node(
                            "6492:6001",
                            "list row",
                            "COMPONENT_SET",
                            1000,
                            200,
                            700,
                            60,
                            children=[row_variant],
                        ),
                        _node(
                            FIXTURE_FRAME_ID,
                            FIXTURE_TITLE,
                            "FRAME",
                            0,
                            0,
                            390,
                            844,
                            fills=[_solid("#fafaf9")],
                            children=[
                                _node(
                                    "6492:42100",
                                    "top bar",
                                    "FRAME",
                                    0,
                                    0,
                                    390,
                                    56,
                                    fills=[_solid("#ffffff")],
                                    interactions=[
                                        _interaction(
                                            "ON_CLICK",
                                            _node_action(
                                                "NAVIGATE",
                                                "6492:42099",
                                                {"type": "SMART_ANIMATE", "duration": 300},
                                            ),
                                        )
                                    ],
                                    children=[
                                        _node(
                                            "6492:42101",
                                            "title",
                                            "TEXT",
                                            24,
                                            16,
                                            342,
                                            24,
                                            characters="Assistant",
                                            style=_text_style(600, 16, 24, -0.32, auto_resize="WIDTH_AND_HEIGHT"),
                                            fills=[_solid("#262b27")],
                                        ),
                                    ],
                                ),
                                _node(
                                    "6492:42110",
                                    "greeting",
                                    "TEXT",
                                    24,
                                    84,
                                    342,
                                    24,
                                    characters="Good evening, Alec",
                                    style=_text_style(600, 18, 24, -0.36, "CENTER", "CENTER", "WIDTH_AND_HEIGHT"),
                                    fills=[_solid("#262b27")],
                                    interactions=[
                                        _interaction(
                                            "ON_CLICK",
                                            {
                                                "type": "SET_VARIABLE",
                                                "variableId": "VariableID:demo/badge-on",
                                                "variableValue": True,
                                            },
                                            {"type": "CONDITIONAL", "conditionalId": "cond-badge"},
                                        )
                                    ],
                                ),
                                _node(
                                    "6492:42120",
                                    "AI form container",
                                    "FRAME",
                                    16,
                                    736,
                                    358,
                                    64,
                                    fills=[_solid("#ffffff")],
                                    cornerRadius=8,
                                    effects=[_drop_shadow(4, 6, -4), _drop_shadow(10, 15, -3)],
                                    children=[
                                        _node(
                                            "6492:42121",
                                            "Ask anything",
                                            "TEXT",
                                            32,
                                            752,
                                            300,
                                            20,
                                            characters="Ask anything, or type @ for tools",
                                            style=_text_style(500, 12, 20),
                                            fills=[_solid("#2e343099")],
                                        ),
                                        _node(
                                            "6492:42122",
                                            "composer action",
                                            "INSTANCE",
                                            326,
                                            750,
                                            36,
                                            36,
                                            componentId="6492:5010",
                                            fills=[],
                                            children=[],
                                            interactions=[
                                                _interaction("ON_HOVER", _change_to("6492:5011")),
                                                _interaction("ON_CLICK", _change_to("6492:5012")),
                                                _key_interaction("space", _change_to("6492:5012")),
                                            ],
                                        ),
                                    ],
                                ),
                                _node(
                                    "6492:42130",
                                    "badge",
                                    "RECTANGLE",
                                    328,
                                    20,
                                    48,
                                    24,
                                    fills=[_solid("#ca8a04")],
                                    rectangleCornerRadii=[12, 12, 0, 0],
                                ),
                                _node(
                                    "6492:42131",
                                    "dot",
                                    "ELLIPSE",
                                    24,
                                    130,
                                    8,
                                    8,
                                    fills=[_solid("#48816d")],
                                    interactions=[
                                        _interaction("ON_CLICK", _node_action("OVERLAY", "6492:42098"))
                                    ],
                                ),
                                _node("6492:42140", "list-checks", "VECTOR", 24, 160, 16, 16, fills=[_solid("#262b27")]),
                                _node(
                                    "6492:42150",
                                    "hidden menu",
                                    "FRAME",
                                    0,
                                    200,
                                    200,
                                    100,
                                    visible=False,
                                    children=[
                                        _node(
                                            "6492:42151",
                                            "menu label",
                                            "TEXT",
                                            12,
                                            212,
                                            100,
                                            16,
                                            characters="Hidden",
                                            style=_text_style(400, 10, 16),
                                            fills=[_solid("#262b27")],
                                        ),
                                    ],
                                ),
                                _node(
                                    "6492:42159",
                                    "list",
                                    "FRAME",
                                    12,
                                    300,
                                    366,
                                    200,
                                    children=[
                                        _node(
                                            "6492:42160",
                                            "row 1",
                                            "INSTANCE",
                                            12,
                                            300,
                                            366,
                                            56,
                                            componentId="6492:6010",
                                            fills=[],
                                            children=[],
                                        ),
                                        _node(
                                            "6492:42161",
                                            "row 2",
                                            "INSTANCE",
                                            12,
                                            364,
                                            366,
                                            56,
                                            componentId="6492:6010",
                                            fills=[],
                                            children=[],
                                        ),
                                        _node(
                                            "6492:42162",
                                            "row 3",
                                            "INSTANCE",
                                            12,
                                            428,
                                            366,
                                            56,
                                            componentId="6492:6010",
                                            fills=[],
                                            children=[],
                                        ),
                                    ],
                                ),
                                _node(
                                    "6492:42170",
                                    "press chip",
                                    "FRAME",
                                    24,
                                    520,
                                    100,
                                    32,
                                    fills=[_solid("#ebeceb")],
                                    interactions=[_interaction("ON_PRESS", _change_to("6492:5012"))],
                                ),
                                _node(
                                    "6492:42180",
                                    "url chip",
                                    "FRAME",
                                    24,
                                    568,
                                    100,
                                    32,
                                    fills=[_solid("#bec0bf")],
                                    interactions=[
                                        _interaction("ON_CLICK", {"type": "OPEN_URL", "url": "https://example.test"})
                                    ],
                                ),
                                _node(
                                    "6492:42195",
                                    "quick actions",
                                    "FRAME",
                                    24,
                                    620,
                                    342,
                                    96,
                                    layoutMode="VERTICAL",
                                    itemSpacing=8,
                                    paddingLeft=12,
                                    paddingRight=12,
                                    paddingTop=16,
                                    paddingBottom=16,
                                    children=[
                                        _node(
                                            "6492:42196",
                                            "action one",
                                            "RECTANGLE",
                                            36,
                                            636,
                                            318,
                                            28,
                                            fills=[_solid("#f1f1ea")],
                                        ),
                                        _node(
                                            "6492:42197",
                                            "action two",
                                            "RECTANGLE",
                                            36,
                                            672,
                                            318,
                                            28,
                                            fills=[_solid("#ebeceb")],
                                            constraints={"vertical": "TOP", "horizontal": "SCALE"},
                                        ),
                                    ],
                                ),
                                _node(
                                    "6492:42190",
                                    "unmanifested logo",
                                    "VECTOR",
                                    300,
                                    160,
                                    40,
                                    40,
                                    fills=[_solid("#262b27")],
                                ),
                            ],
                        ),
                        _node(
                            "6492:42099",
                            "Assistant (detail)",
                            "FRAME",
                            390,
                            0,
                            390,
                            844,
                            fills=[_solid("#fafaf9")],
                            children=[
                                _node(
                                    "6492:42011",
                                    "detail title",
                                    "TEXT",
                                    414,
                                    20,
                                    342,
                                    24,
                                    characters="Thread",
                                    style=_text_style(600, 16, 24),
                                    fills=[_solid("#262b27")],
                                ),
                                _node(
                                    "6492:42021",
                                    "back",
                                    "FRAME",
                                    414,
                                    56,
                                    80,
                                    32,
                                    fills=[_solid("#ebeceb")],
                                    interactions=[_interaction("ON_CLICK", _node_action("BACK"))],
                                ),
                                _node(
                                    "6492:42012",
                                    "detail body",
                                    "TEXT",
                                    414,
                                    120,
                                    342,
                                    20,
                                    characters="Nothing to see here",
                                    style=_text_style(400, 12, 20),
                                    fills=[_solid("#2e343099")],
                                ),
                            ],
                        ),
                        _node(
                            "6492:42098",
                            "Assistant help",
                            "FRAME",
                            46,
                            200,
                            300,
                            200,
                            fills=[_solid("#ffffff")],
                            cornerRadius=12,
                            effects=[_drop_shadow(4, 12, -4)],
                            children=[
                                _node(
                                    "6492:42013",
                                    "help text",
                                    "TEXT",
                                    62,
                                    216,
                                    268,
                                    24,
                                    characters="Need a hand?",
                                    style=_text_style(500, 12, 20),
                                    fills=[_solid("#262b27")],
                                ),
                                _node(
                                    "6492:42022",
                                    "close",
                                    "FRAME",
                                    62,
                                    340,
                                    72,
                                    32,
                                    fills=[_solid("#ebeceb")],
                                    interactions=[
                                        _interaction("ON_CLICK", _node_action("CLOSE_OVERLAY"))
                                    ],
                                ),
                            ],
                        ),
                    ],
                }
            ],
        },
        "components": {
            "6492:5010": {"key": "c5010", "name": "State=Default", "componentSetId": "6492:5001"},
            "6492:5011": {"key": "c5011", "name": "State=Hover", "componentSetId": "6492:5001"},
            "6492:5012": {"key": "c5012", "name": "State=Active", "componentSetId": "6492:5001"},
            "6492:6010": {"key": "c6010", "name": "Type=Message, State=Default", "componentSetId": "6492:6001"},
        },
        "componentSets": {
            "6492:5001": {"key": "s5001", "name": "composer action"},
            "6492:6001": {"key": "s6001", "name": "list row"},
        },
        "conditionals": {
            "cond-badge": {
                "expression": {"variableId": "VariableID:demo/badge-on"},
                "actionA": [
                    {
                        "type": "SET_VARIABLE",
                        "variableId": "VariableID:demo/badge-log",
                        "variableValue": "seen",
                    }
                ],
                "actionB": [
                    {
                        "type": "SET_VARIABLE",
                        "variableId": "VariableID:demo/badge-log",
                        "variableValue": "skipped",
                    }
                ],
            }
        },
    }


# ── helpers ────────────────────────────────────────────────────────────────


class _NoopHDISource:
    def poll(self, window_active: bool, ts_ns: int) -> list[Any]:
        return []


class _RecordingScene:
    """Records draw calls with the core SceneFrame capability surface.

    Mirrors ``luvatrix.app.SceneFrame``'s method signatures exactly
    (rounded_rect has no stroke params on the core target; circle and
    text carry their full extensions) so ``draw_figma_scene``'s
    feature-detection produces the same call set it produces for the
    real core target.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _record(self, name: str, **kwargs: Any) -> None:
        self.calls.append((name, dict(kwargs)))

    def rect(self, *, x: float, y: float, width: float, height: float, color: Any, z_index: int = 0) -> None:
        self._record("rect", x=x, y=y, width=width, height=height, color=color, z_index=z_index)

    def rounded_rect(
        self,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        radius: float,
        color: Any,
        z_index: int = 0,
    ) -> None:
        self._record(
            "rounded_rect",
            x=x,
            y=y,
            width=width,
            height=height,
            radius=radius,
            color=color,
            z_index=z_index,
        )

    def circle(
        self,
        *,
        cx: float,
        cy: float,
        radius: float,
        fill: Any,
        stroke: Any = (0, 0, 0, 0),
        stroke_width: float = 0.0,
        z_index: int = 0,
    ) -> None:
        self._record(
            "circle",
            cx=cx,
            cy=cy,
            radius=radius,
            fill=fill,
            stroke=stroke,
            stroke_width=stroke_width,
            z_index=z_index,
        )

    def text(
        self,
        text: str,
        *,
        x: float,
        y: float,
        font_size_px: float = 14.0,
        color: Any = (255, 255, 255, 255),
        z_index: int = 0,
        font_family: str | None = None,
        max_width_px: float | None = None,
        line_height_px: float | None = None,
        letter_spacing_px: float = 0.0,
        font_weight: int = 400,
        align_horizontal: str = "LEFT",
        align_vertical: str = "TOP",
        box_width_px: float | None = None,
        box_height_px: float | None = None,
    ) -> None:
        self._record(
            "text",
            text=text,
            x=x,
            y=y,
            font_size_px=font_size_px,
            color=color,
            font_family=font_family,
            max_width_px=max_width_px,
            line_height_px=line_height_px,
            letter_spacing_px=letter_spacing_px,
            font_weight=font_weight,
            align_horizontal=align_horizontal,
            align_vertical=align_vertical,
            box_width_px=box_width_px,
            box_height_px=box_height_px,
            z_index=z_index,
        )

    def image(
        self,
        asset: str,
        *,
        x: float,
        y: float,
        width: float,
        height: float,
        opacity: float = 1.0,
        z_index: int = 0,
    ) -> None:
        self._record(
            "image",
            asset=asset,
            x=x,
            y=y,
            width=width,
            height=height,
            opacity=opacity,
            z_index=z_index,
        )

    def shadow(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        radius: float,
        color: Any,
        *,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
        blur_radius: float = 0.0,
        spread: float = 0.0,
        z_index: int = 0,
    ) -> None:
        self._record(
            "shadow",
            x=x,
            y=y,
            width=width,
            height=height,
            radius=radius,
            color=color,
            offset_x=offset_x,
            offset_y=offset_y,
            blur_radius=blur_radius,
            spread=spread,
            z_index=z_index,
        )


def _normalize_stream(calls: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """Drop z_index: it is the submission sequence by construction."""
    return [
        (name, {key: value for key, value in kwargs.items() if key != "z_index"})
        for name, kwargs in calls
    ]


def _fixture_root():
    document = parse_figma_document(_fixture_document())
    root = document.find_by_id(FIXTURE_FRAME_ID)
    assert root is not None
    return document, root


def _compile_fixture() -> GeneratedApp:
    document, _ = _fixture_root()
    return compile_figma_app(
        document,
        frame_id=FIXTURE_FRAME_ID,
        app_id=FIXTURE_APP_ID,
        assets=FIXTURE_ASSETS,
        emit_scene=True,
    )


def _compile_fixture_plain() -> GeneratedApp:
    document, _ = _fixture_root()
    return compile_figma_app(
        document,
        frame_id=FIXTURE_FRAME_ID,
        app_id=FIXTURE_APP_ID,
        assets=FIXTURE_ASSETS,
    )


def _mapping(variant_overrides: dict[str, dict[str, str]] | None = None):
    document, root = _fixture_root()
    library = build_component_library(document)
    return map_figma_frame_to_scene(
        root,
        assets=_effective_assets(),
        component_library=library,
        variant_overrides=variant_overrides,
    )


def _plan():
    document, root = _fixture_root()
    library = build_component_library(document)
    return plan_figma_frame(root, assets=_effective_assets(), component_library=library)


def _committed_files() -> set[Path]:
    return {
        path
        for path in EXAMPLE_DIR.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


class _GeneratedModuleTestCase(unittest.TestCase):
    """Base class that imports the committed generated package cleanly."""

    def _load_generated(self, module_name: str):
        path = str(EXAMPLE_DIR)
        self.addCleanup(self._unload_generated)
        if path not in sys.path:
            sys.path.insert(0, path)
        importlib.invalidate_caches()
        try:
            return importlib.import_module(f"generated.{module_name}")
        except ImportError as exc:
            self.fail(f"generated package missing or unloadable: {exc}")

    def _unload_generated(self) -> None:
        for name in [name for name in sys.modules if name == "generated" or name.startswith("generated.")]:
            del sys.modules[name]
        while str(EXAMPLE_DIR) in sys.path:
            sys.path.remove(str(EXAMPLE_DIR))
        importlib.invalidate_caches()


# ── output allowlist and regeneration safety ───────────────────────────────


class FigmaCodegenAllowlistTests(unittest.TestCase):
    def test_compiler_emits_only_the_allowlisted_file_set(self) -> None:
        generated = _compile_fixture()
        paths = tuple(path for path, _ in generated.files)
        self.assertEqual(paths, GENERATED_FILES)
        for path in paths:
            self.assertTrue(
                path == "app.toml" or path.startswith("generated/"),
                f"emitted path outside the codegen allowlist: {path}",
            )

    def test_writer_rejects_non_allowlisted_output(self) -> None:
        for rogue in ("app_main.py", "secrets.py", "generated/../evil.py", "/etc/evil.py", "assets/icon.png"):
            with tempfile.TemporaryDirectory() as tmp:
                app = GeneratedApp(
                    app_id="examples.bad",
                    frame_id="6492:1",
                    files=((rogue, "evil"),),
                    stats=FigmaSceneStats(),
                    warnings=(),
                    logical_size=(1, 1),
                )
                with self.assertRaises(FigmaCodegenError, msg=rogue):
                    write_generated_app(app, Path(tmp))
                written = [str(path.relative_to(tmp)) for path in Path(tmp).rglob("*") if path.is_file()]
                self.assertEqual(written, [], msg=rogue)

    def test_regeneration_is_byte_identical(self) -> None:
        first = _compile_fixture()
        second = _compile_fixture()
        self.assertEqual(first.files, second.files)
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(first.digest, GOLDEN_DIGEST)
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            write_generated_app(first, Path(tmp_a))
            write_generated_app(second, Path(tmp_b))
            for relpath in GENERATED_FILES:
                text_a = (Path(tmp_a) / relpath).read_text(encoding="utf-8")
                text_b = (Path(tmp_b) / relpath).read_text(encoding="utf-8")
                self.assertEqual(text_a, text_b, msg=relpath)

    def test_committed_example_is_the_regeneration_golden(self) -> None:
        generated = _compile_fixture()
        expected = {EXAMPLE_DIR / "app_main.py"} | {EXAMPLE_DIR / relpath for relpath in GENERATED_FILES}
        self.assertEqual(
            _committed_files(),
            expected,
            "example tree must contain only hand + generated files",
        )
        for relpath, text in generated.files:
            self.assertEqual((EXAMPLE_DIR / relpath).read_text(encoding="utf-8"), text, msg=relpath)

    def test_write_preserves_hand_files_and_prunes_stale_generated_files(self) -> None:
        generated = _compile_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "assistant_native"
            work.mkdir()
            (work / "app_main.py").write_text("HAND SEAM SENTINEL\n", encoding="utf-8")
            (work / "hand_helpers.py").write_text("HAND HELPER SENTINEL\n", encoding="utf-8")
            stale = work / "generated"
            stale.mkdir()
            (stale / "stale_screen.py").write_text("STALE\n", encoding="utf-8")
            (work / "app.toml").write_text('app_id = "stale"\n', encoding="utf-8")

            write_generated_app(generated, work)

            self.assertEqual((work / "app_main.py").read_text(encoding="utf-8"), "HAND SEAM SENTINEL\n")
            self.assertEqual((work / "hand_helpers.py").read_text(encoding="utf-8"), "HAND HELPER SENTINEL\n")
            self.assertFalse((stale / "stale_screen.py").exists())
            for relpath, text in generated.files:
                self.assertEqual((work / relpath).read_text(encoding="utf-8"), text, msg=relpath)


# ── anchors, seams, and emitted content ─────────────────────────────────────


class FigmaCodegenEmissionTests(_GeneratedModuleTestCase):
    def test_screen_and_component_registries_carry_node_id_anchors(self) -> None:
        screens = self._load_generated("screens")
        components = self._load_generated("components")
        self.assertEqual(screens.SCREENS, {FIXTURE_FRAME_ID: screens.build_screen})
        self.assertEqual(screens.SCREEN_NODE_IDS, {"build_screen": FIXTURE_FRAME_ID})
        self.assertEqual(screens.LOGICAL_SIZE, (390, 844))
        expected_builders = {
            "build_composer_action__6492_42122": "6492:42122",
            "build_composer_action__6492_42122__state_default": "6492:42122",
            "build_composer_action__6492_42122__state_hover": "6492:42122",
            "build_composer_action__6492_42122__state_active": "6492:42122",
            "build_row_1__6492_42160": "6492:42160",
            "build_row_2__6492_42161": "6492:42161",
            "build_row_3__6492_42162": "6492:42162",
        }
        self.assertEqual(components.BUILDER_NODE_IDS, expected_builders)
        document, _ = _fixture_root()
        doc_ids = {node.id for node in document.root.walk()}
        for node_id in components.BUILDER_NODE_IDS.values():
            self.assertIn(node_id, doc_ids)

    def test_every_painted_node_is_anchored_in_emitted_sources(self) -> None:
        # The expected anchor set is every node painted by ANY compiled
        # stream: the default mapping plus one mapping per D7 flip variant.
        plan = _plan()
        expected_ids = {paint.source.id.removesuffix(":expanded") for paint in plan.paints}
        interactions = self._load_generated("interactions")
        for instance_id, flips in interactions.VARIANT_FLIPS.items():
            for variant_key in flips.values():
                properties = dict(part.split("=", 1) for part in variant_key.split(", "))
                document, root = _fixture_root()
                override_plan = plan_figma_frame(
                    root,
                    assets=FIXTURE_ASSETS,
                    component_library=build_component_library(document),
                    variant_overrides={instance_id: properties},
                )
                expected_ids |= {
                    paint.source.id.removesuffix(":expanded") for paint in override_plan.paints
                }
        self.assertTrue(expected_ids)
        generated = _compile_fixture()
        sources = "\n".join(
            text
            for path, text in generated.files
            if path in ("generated/screens.py", "generated/components.py")
        )
        anchor_ids = {
            line.split("`")[1]
            for line in sources.splitlines()
            if line.strip().startswith("# figma `")
        }
        self.assertEqual(expected_ids, anchor_ids)
        document, _ = _fixture_root()
        doc_ids = {node.id for node in document.root.walk()}
        self.assertTrue(anchor_ids.issubset(doc_ids), f"anchors referencing unknown nodes: {anchor_ids - doc_ids}")

    def test_variant_flip_table_is_d7_scoped(self) -> None:
        interactions = self._load_generated("interactions")
        self.assertEqual(
            interactions.VARIANT_FLIPS,
            {"6492:42122": {"ON_HOVER": "State=Hover", "ON_CLICK": "State=Active"}},
        )
        self.assertEqual(interactions.FLIP_TARGET_BOXES, {"6492:42122": (326.0, 750.0, 36.0, 36.0)})

    def test_repeat_region_binding_seam_matches_binding_conventions(self) -> None:
        bindings = self._load_generated("bindings")
        self.assertEqual(
            bindings.REPEAT_REGIONS,
            {
                "6492:42159": {
                    "component_set_id": "6492:6001",
                    "template_instance_id": "6492:42160",
                    "row_width": 366.0,
                    "row_height": 56.0,
                    "pitch": 64.0,
                    "fields": ("title", "meta"),
                }
            },
        )

    def test_assets_are_referenced_not_inlined(self) -> None:
        assets = self._load_generated("assets")
        self.assertEqual(assets.ASSET_REFS, FIXTURE_ASSETS)
        self.assertEqual(assets.BAKE_ASSETS, FIXTURE_BAKE_ASSETS)
        self.assertEqual(assets.ASSET_FOR, _effective_assets())
        self.assertEqual(assets.ASSET_IDS, tuple(sorted(_effective_assets().values())))
        generated = _compile_fixture()
        for path, text in generated.files:
            if path.endswith(".py"):
                self.assertNotIn("rgba=", text, msg=path)
                self.assertNotIn("base64", text.lower(), msg=path)
        for path in _committed_files():
            self.assertNotIn(path.suffix.lower(), _BINARY_SUFFIXES, msg=str(path))

    def test_stats_and_warnings_match_the_scene_mapping(self) -> None:
        generated = _compile_fixture()
        mapping = _mapping()
        self.assertEqual(dataclasses.asdict(generated.stats), dataclasses.asdict(mapping.stats))
        # The mapping is drawn with the enriched asset set (manifest plus
        # baked fallbacks) — the same set the emitted plans use — so the
        # census agreement below is the NATIVE-04 bake contract: the
        # unmanifested vector paints as an image instead of warn+skip.
        self.assertEqual(
            dataclasses.asdict(mapping.stats),
            {
                "rects": 6,
                "rounded_rects": 6,
                "circles": 1,
                "texts": 9,
                "images": 2,
                "shadows": 2,
                "skipped_hidden": 2,
                "skipped_unsupported": 0,
            },
        )
        # Plan warnings survive verbatim; codegen adds its own (bake
        # assignment, flip-table drops, multi-CHANGE_TO notices).
        for warning in mapping.warnings:
            self.assertIn(warning, generated.warnings)
        self.assertTrue(
            any(
                "6492:42190" in warning and FIXTURE_BAKE_ASSETS["6492:42190"] in warning
                for warning in generated.warnings
            ),
            generated.warnings,
        )

    def test_tokens_constants_match_mapping_paints(self) -> None:
        tokens = self._load_generated("tokens")
        mapping = _mapping()
        color_values = {getattr(node, "color_rgba", None) for node in mapping.frame.nodes}
        color_values |= {
            fill
            for node in mapping.frame.nodes
            for fill in (getattr(node, "fill_rgba", None), getattr(node, "stroke_rgba", None))
            if fill is not None
        }
        color_values.discard(None)
        token_colors = {
            value
            for name, value in vars(tokens).items()
            if name.startswith("COLOR_") and isinstance(value, tuple)
        }
        self.assertTrue(color_values.issubset(token_colors), color_values - token_colors)
        self.assertEqual(tokens.CLEAR_COLOR, (250, 250, 249, 255))
        font_values = {
            value
            for name, value in vars(tokens).items()
            if name.startswith("FONT_") and isinstance(value, tuple)
        }
        expected_fonts = {
            (node.font_family, node.font_weight, node.font_size_px, node.line_height_px, node.letter_spacing_px)
            for node in mapping.frame.nodes
            if isinstance(node, SceneTextNode)
        }
        self.assertEqual(expected_fonts, font_values)

    def test_change_to_target_outside_the_instance_set_is_skipped_with_warning(self) -> None:
        document_data = _fixture_document()
        canvas = document_data["document"]["children"][0]
        frame = canvas["children"][2]
        composer = frame["children"][2]["children"][1]
        composer["interactions"].append(_interaction("ON_CLICK", _change_to("6492:6010")))
        document = parse_figma_document(document_data)
        generated = compile_figma_app(
            document,
            frame_id=FIXTURE_FRAME_ID,
            app_id=FIXTURE_APP_ID,
            assets=FIXTURE_ASSETS,
        )
        interactions_source = dict(generated.files)["generated/interactions.py"]
        self.assertNotIn('"6492:42170"', interactions_source)
        self.assertTrue(
            any("6492:6010" in warning for warning in generated.warnings),
            generated.warnings,
        )
        # The resolvable flips for the instance survive the skipped target.
        self.assertIn("'ON_HOVER': 'State=Hover'", interactions_source)
        self.assertIn("'ON_CLICK': 'State=Active'", interactions_source)


# ── visit-order contract (the oracle is draw_figma_scene) ──────────────────


class FigmaCodegenVisitOrderTests(_GeneratedModuleTestCase):
    def test_emitted_stream_matches_scene_mapping(self) -> None:
        screens = self._load_generated("screens")
        oracle = _RecordingScene()
        draw_figma_scene(oracle, _mapping())
        emitted = _RecordingScene()
        screens.build_screen(emitted)
        self.assertEqual(_normalize_stream(emitted.calls), _normalize_stream(oracle.calls))

    def test_variant_choice_stream_matches_mapping_with_overrides(self) -> None:
        screens = self._load_generated("screens")
        for variant_key, props in (
            ("State=Hover", {"State": "Hover"}),
            ("State=Active", {"State": "Active"}),
        ):
            oracle = _RecordingScene()
            draw_figma_scene(oracle, _mapping(variant_overrides={"6492:42122": props}))
            emitted = _RecordingScene()
            screens.build_screen(emitted, variant_choices={"6492:42122": variant_key})
            self.assertEqual(
                _normalize_stream(emitted.calls),
                _normalize_stream(oracle.calls),
                msg=variant_key,
            )

    def test_unknown_variant_choice_is_rejected(self) -> None:
        screens = self._load_generated("screens")
        with self.assertRaises(ValueError):
            screens.build_screen(_RecordingScene(), variant_choices={"6492:42122": "State=Nope"})

    def test_scene_end_to_end_nodes_match_mapping(self) -> None:
        screens = self._load_generated("screens")
        ctx = AppRuntime(
            matrix=WindowMatrix(390, 844),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        ctx.scene_buffer = SceneGraphBuffer()
        app = App()
        app.init(ctx)
        with app.frame(clear=screens.CLEAR_COLOR, retained=True) as frame:
            screens.build_screen(frame)
        latest = ctx.scene_buffer.latest_frame()
        assert latest is not None

        mapping = _mapping()
        self.assertEqual(screens.CLEAR_COLOR, mapping.frame.nodes[0].color_rgba)
        clear_node = next(node for node in latest.nodes if isinstance(node, ClearNode))
        self.assertEqual(clear_node.color_rgba, mapping.frame.nodes[0].color_rgba)
        expected = tuple(
            dataclasses.replace(node, z_index=0)
            for node in mapping.frame.nodes
            if not isinstance(node, ClearNode)
        )
        actual = tuple(
            dataclasses.replace(node, z_index=0)
            for node in latest.nodes
            if not isinstance(node, ClearNode)
        )
        self.assertEqual(actual, expected)


# ── layout baking goldens (NATIVE-04) ───────────────────────────────────────


class FigmaCodegenLayoutBakingTests(_GeneratedModuleTestCase):
    """Baked layout: emitted geometry equals the REST-resolved boxes.

    D5: Figma resolves auto-layout into absolute boxes server-side; the
    emitter bakes those verbatim and never re-derives layout. D8:
    constraint-carrying frames bake absolute. The #411 textAutoResize
    rule: auto-width text carries the measured box, wrapped text keeps
    the wrap constraint.
    """

    def _emitted_calls(self) -> list[tuple[str, dict[str, Any]]]:
        screens = self._load_generated("screens")
        emitted = _RecordingScene()
        screens.build_screen(emitted)
        return _normalize_stream(emitted.calls)

    def test_auto_layout_children_bake_rest_resolved_absolute_boxes(self) -> None:
        calls = self._emitted_calls()
        by_color = {kwargs["color"]: kwargs for name, kwargs in calls if name == "rect"}
        # Golden positions: the auto-layout frame's REST-resolved child
        # boxes (padding 12/16, item spacing 8) baked verbatim.
        self.assertEqual(
            by_color[(241, 241, 234, 255)],
            {"x": 36.0, "y": 636.0, "width": 318.0, "height": 28.0, "color": (241, 241, 234, 255)},
        )
        self.assertEqual(
            by_color[(235, 236, 235, 255)],
            {"x": 36.0, "y": 672.0, "width": 318.0, "height": 28.0, "color": (235, 236, 235, 255)},
        )

    def test_constraint_frames_bake_absolute_per_d8(self) -> None:
        calls = self._emitted_calls()
        constrained = [
            kwargs for name, kwargs in calls if name == "rect" and kwargs["y"] == 672.0
        ]
        self.assertEqual(len(constrained), 1)
        # The TOP/SCALE constraint is ignored (D8): the child bakes at its
        # absoluteBoundingBox, exactly where the web mapping renders it.
        self.assertEqual(constrained[0]["x"], 36.0)
        self.assertEqual(constrained[0]["color"], (235, 236, 235, 255))

    def test_auto_width_text_carries_measured_boxes(self) -> None:
        calls = self._emitted_calls()
        texts = {kwargs["text"]: kwargs for name, kwargs in calls if name == "text"}
        # textAutoResize: WIDTH_AND_HEIGHT — no wrap constraint, but the
        # measured box travels (box_width/box_height) for placement parity.
        title = texts["Assistant"]
        self.assertIsNone(title["max_width_px"])
        self.assertEqual(title["box_width_px"], 342.0)
        self.assertEqual(title["box_height_px"], 24.0)
        greeting = texts["Good evening, Alec"]
        self.assertIsNone(greeting["max_width_px"])
        self.assertEqual(greeting["box_width_px"], 342.0)
        # Wrapped text keeps the box width as the wrap constraint.
        ask = texts["Ask anything, or type @ for tools"]
        self.assertEqual(ask["max_width_px"], 300.0)


# ── fallback bake list (NATIVE-04) ─────────────────────────────────────────


class FigmaCodegenFallbackBakeTests(_GeneratedModuleTestCase):
    """Every vector the mapping would warn+skip gets a baked asset."""

    def test_bake_list_matches_mapping_warn_skip_set(self) -> None:
        from luvatrix_core.core.figma_codegen import compute_bake_assets

        document, _ = _fixture_root()
        self.assertEqual(
            compute_bake_assets(document, frame_id=FIXTURE_FRAME_ID, assets=FIXTURE_ASSETS),
            FIXTURE_BAKE_ASSETS,
        )
        generated = _compile_fixture()
        self.assertTrue(
            any(
                "6492:42190" in warning and FIXTURE_BAKE_ASSETS["6492:42190"] in warning
                for warning in generated.warnings
            ),
            generated.warnings,
        )
        assets = self._load_generated("assets")
        self.assertEqual(assets.BAKE_ASSETS, FIXTURE_BAKE_ASSETS)

    def test_bake_list_covers_variant_only_vectors(self) -> None:
        # Local Bugbot finding (NATIVE-04 pass): the probe plan expands
        # collapsed instances with their default variant only, so a
        # vector that exists solely in a non-default variant (here, an
        # extra glyph added to State=Hover) never enters the skip
        # records — it must still get a baked asset and paint as an
        # image draw inside that variant's builder, without leaking
        # into the default screen stream.
        from luvatrix_core.core.figma_codegen import compute_bake_assets

        document_data = _fixture_document()
        canvas = document_data["document"]["children"][0]
        composer_set = canvas["children"][0]
        hover = next(child for child in composer_set["children"] if child["id"] == "6492:5011")
        hover["children"].append(
            _node("6492:5016", "hover glyph", "VECTOR", 1012, 52, 12, 12, fills=[_solid("#262b27")])
        )
        document = parse_figma_document(document_data)
        bake = compute_bake_assets(document, frame_id=FIXTURE_FRAME_ID, assets=FIXTURE_ASSETS)
        self.assertEqual(
            bake,
            {
                **FIXTURE_BAKE_ASSETS,
                "6492:5016": "assets/baked/hover_glyph-6492_5016.svg",
            },
        )
        generated = compile_figma_app(
            document,
            frame_id=FIXTURE_FRAME_ID,
            app_id=FIXTURE_APP_ID,
            assets=FIXTURE_ASSETS,
        )
        components_source = dict(generated.files)["generated/components.py"]
        self.assertIn("assets.ASSET_FOR['6492:5016']", components_source)
        screens_source = dict(generated.files)["generated/screens.py"]
        self.assertNotIn("6492:5016", screens_source)
        self.assertTrue(
            any("6492:5016" in warning for warning in generated.warnings),
            generated.warnings,
        )

    def test_baked_nodes_paint_as_image_draws(self) -> None:
        screens = self._load_generated("screens")
        emitted = _RecordingScene()
        screens.build_screen(emitted)
        image_assets = [kwargs["asset"] for name, kwargs in _normalize_stream(emitted.calls) if name == "image"]
        self.assertEqual(sorted(image_assets), sorted(_effective_assets().values()))

    def test_hidden_subtrees_do_not_get_bake_assets(self) -> None:
        assets = self._load_generated("assets")
        for node_id in ("6492:42150", "6492:42151"):
            self.assertNotIn(node_id, assets.BAKE_ASSETS)
            self.assertNotIn(node_id, assets.ASSET_FOR)


# ── deferred lows folded from the NATIVE-03 review (trivial tier) ──────────


class FigmaCodegenDeferredLowTests(unittest.TestCase):
    """Flip-table hygiene and TOML emission hardening."""

    def _compile_document(self, document_data) -> GeneratedApp:
        document = parse_figma_document(document_data)
        return compile_figma_app(
            document,
            frame_id=FIXTURE_FRAME_ID,
            app_id=FIXTURE_APP_ID,
            assets=FIXTURE_ASSETS,
        )

    def test_flip_entries_for_unbuildable_instances_are_filtered_with_warning(self) -> None:
        document_data = _fixture_document()
        canvas = document_data["document"]["children"][0]
        frame = canvas["children"][2]
        # The composer instance gains children, so it no longer compiles
        # into a component builder — its flip table entry must drop with
        # a warning instead of dangling in VARIANT_FLIPS.
        composer = frame["children"][2]["children"][1]
        composer["children"] = [
            _node("6492:42123", "child rect", "RECTANGLE", 330, 752, 8, 8, fills=[_solid("#262b27")])
        ]
        generated = self._compile_document(document_data)
        interactions_source = dict(generated.files)["generated/interactions.py"]
        self.assertNotIn("6492:42122", interactions_source)
        self.assertTrue(
            any("6492:42122" in warning and "flip" in warning for warning in generated.warnings),
            generated.warnings,
        )

    def test_multiple_change_to_actions_last_write_wins_with_warning(self) -> None:
        document_data = _fixture_document()
        canvas = document_data["document"]["children"][0]
        frame = canvas["children"][2]
        composer = frame["children"][2]["children"][1]
        click = next(i for i in composer["interactions"] if i["trigger"]["type"] == "ON_CLICK")
        click["actions"].append(_change_to("6492:5011"))
        generated = self._compile_document(document_data)
        interactions_source = dict(generated.files)["generated/interactions.py"]
        # Last write wins: the appended State=Hover action overwrites the
        # original State=Active target for ON_CLICK.
        self.assertIn("'ON_CLICK': 'State=Hover'", interactions_source)
        self.assertIn("'ON_HOVER': 'State=Hover'", interactions_source)
        self.assertTrue(
            any(
                "multiple CHANGE_TO actions" in warning and "ON_CLICK" in warning
                for warning in generated.warnings
            ),
            generated.warnings,
        )

    def test_app_toml_escapes_basic_strings(self) -> None:
        document_data = _fixture_document()
        canvas = document_data["document"]["children"][0]
        frame = canvas["children"][2]
        # The emitter collapses whitespace in titles, so the escaping
        # contract here is quotes and backslashes (a raw title would
        # break TOML parsing outright).
        frame["name"] = 'He said "hi" \\ bye'
        document = parse_figma_document(document_data)
        generated = compile_figma_app(
            document,
            frame_id=FIXTURE_FRAME_ID,
            app_id=FIXTURE_APP_ID,
            assets=FIXTURE_ASSETS,
        )
        manifest = tomllib.loads(dict(generated.files)["app.toml"])
        self.assertEqual(manifest["display"]["title"], 'He said "hi" \\ bye')


# ── emitted-code safety and the committed example app ─────────────────────



class FigmaCodegenSafetyTests(_GeneratedModuleTestCase):
    def test_emitted_sources_have_no_runtime_doc_model_dependency(self) -> None:
        allowed_modules = {"assets", "bindings", "components", "interactions", "screens", "tokens"}
        for relpath in GENERATED_PACKAGE_FILES:
            source = (EXAMPLE_DIR / relpath).read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Import):
                    self.fail(f"{relpath}: absolute import in generated code: {ast.dump(node)}")
                if isinstance(node, ast.ImportFrom):
                    self.assertEqual(node.level, 1, f"{relpath}: only package-relative imports allowed")
                    if node.module is None:
                        self.assertLessEqual({alias.name for alias in node.names}, allowed_modules, relpath)
                    else:
                        self.assertIn(node.module, allowed_modules, relpath)

    def test_emitted_sources_contain_no_dynamic_code_or_secret_access(self) -> None:
        forbidden_calls = {"eval", "exec", "compile", "__import__", "open", "system", "popen"}
        for relpath in GENERATED_PACKAGE_FILES:
            source = (EXAMPLE_DIR / relpath).read_text(encoding="utf-8")
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call):
                    func = node.func
                    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                    self.assertNotIn(name, forbidden_calls, f"{relpath}: forbidden call {name}")
                if isinstance(node, ast.Attribute) and node.attr == "environ":
                    self.fail(f"{relpath}: environment access in generated code")

    def test_generated_app_passes_headless_validation(self) -> None:
        validation = validate_app_install(EXAMPLE_DIR, render="headless")
        self.assertTrue(validation.ok)

    def test_generated_app_manifest_declares_native_scene_surface(self) -> None:
        manifest = tomllib.loads((EXAMPLE_DIR / "app.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["app_id"], FIXTURE_APP_ID)
        self.assertEqual(manifest["protocol_version"], "3")
        self.assertEqual(manifest["entrypoint"], "app_main:create")
        self.assertEqual(manifest["required_capabilities"], ["window.write"])
        self.assertEqual(manifest["display"]["native_width"], 390)
        self.assertEqual(manifest["display"]["native_height"], 844)
        self.assertEqual(manifest["display"]["title"], FIXTURE_TITLE)
        self.assertEqual(manifest["render"]["preferred"], "scene")

    def test_hand_seam_entrypoint_loads_and_renders_one_frame(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "assistant_native_app_main_test", EXAMPLE_DIR / "app_main.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.addCleanup(self._unload_generated)
        try:
            app_object = module.create()
        except ImportError as exc:
            self.fail(f"hand seam entrypoint failed to load: {exc}")
        ctx = AppRuntime(
            matrix=WindowMatrix(390, 844),
            hdi=HDIThread(source=_NoopHDISource()),
            sensor_manager=SensorManagerThread(providers={}),
        ).build_context({"window.write"})
        ctx.scene_buffer = SceneGraphBuffer()
        app_object.init(ctx)
        app_object.loop(ctx, 1.0 / 60.0)
        latest = ctx.scene_buffer.latest_frame()
        assert latest is not None
        self.assertTrue(latest.nodes)
        app_object.loop(ctx, 1.0 / 60.0)  # retained revision tick
        app_object.stop(ctx)

    def test_cli_validate_app_headless_passes(self) -> None:
        result = subprocess.run(
            [sys.executable, "main.py", "validate-app", str(EXAMPLE_DIR), "--render", "headless"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)


# ── compiler input boundaries ───────────────────────────────────────────────


class FigmaCodegenBoundaryTests(unittest.TestCase):
    def test_unknown_frame_id_is_rejected(self) -> None:
        document, _ = _fixture_root()
        with self.assertRaises(FigmaCodegenError):
            compile_figma_app(document, frame_id="nope:1", app_id=FIXTURE_APP_ID)

    def test_non_frame_root_is_rejected(self) -> None:
        document, _ = _fixture_root()
        with self.assertRaises(FigmaCodegenError):
            compile_figma_app(document, frame_id="6492:42110", app_id=FIXTURE_APP_ID)

    def test_empty_app_id_is_rejected(self) -> None:
        document, _ = _fixture_root()
        with self.assertRaises(FigmaCodegenError):
            compile_figma_app(document, frame_id=FIXTURE_FRAME_ID, app_id="")


# ── RUST-09: figma authoring emits the scene format ────────────────────────


SCENE_FILE = "generated/scene.json"
PROTOTYPE_FILE = "generated/prototype.json"
SCENE_ASSETS_FILE = "generated/scene-assets.json"

COMPOSER_INSTANCE_ID = "6492:42122"
DETAIL_FRAME_ID = "6492:42099"
OVERLAY_FRAME_ID = "6492:42098"
MAIN_HIT_NODE_IDS = {
    "6492:42100",  # top bar: on_click navigate to the detail frame
    "6492:42110",  # greeting: set_variable + conditional
    "6492:42122",  # composer instance: hover/click/key variant flips
    "6492:42131",  # dot: on_click overlay
    "6492:42170",  # press chip: on_press change_to (outside any instance)
    "6492:42180",  # url chip: on_click url
}


def _scene_files(generated: GeneratedApp) -> dict[str, str]:
    return dict(generated.files)


def _load_prototype(generated: GeneratedApp) -> dict[str, Any]:
    return json.loads(_scene_files(generated)[PROTOTYPE_FILE])


def _load_scene(generated: GeneratedApp) -> dict[str, Any]:
    return json.loads(_scene_files(generated)[SCENE_FILE])


def _load_scene_assets(generated: GeneratedApp) -> dict[str, Any]:
    return json.loads(_scene_files(generated)[SCENE_ASSETS_FILE])


class FigmaSceneEmissionTests(unittest.TestCase):
    """RUST-09: the codegen-twin scene emitter (stage A contracts).

    Same doc-model walk (``plan_figma_frame``), new emitter: the emitted
    scene bundle must be byte-identical on regeneration, its node stream
    equal to the mapping oracle the Python builders replay, and its
    prototype round-trip the RUST-06 interpreter goldens (the Rust side
    replays the committed ``examples/assistant_native/generated/
    prototype.json`` in ``emitted_prototype.rs``).
    """

    def test_scene_emission_adds_exactly_the_three_bundle_files(self) -> None:
        plain = _compile_fixture_plain()
        emitted = _compile_fixture()
        self.assertEqual(tuple(path for path, _ in emitted.files), GENERATED_FILES)
        self.assertEqual(
            tuple(path for path, _ in plain.files),
            PYTHON_APP_FILES,
            "emit_scene=False keeps the Python-only file set",
        )
        for relpath in (SCENE_FILE, PROTOTYPE_FILE, SCENE_ASSETS_FILE):
            self.assertIn(relpath, _scene_files(emitted))

    def test_emitted_scene_node_stream_equals_the_mapping_oracle(self) -> None:
        """Visit-order contract: scene.json == the mapping frame, node for node."""
        from luvatrix_core.core.scene_format import loads_document

        emitted = _compile_fixture()
        scene = loads_document(_scene_files(emitted)[SCENE_FILE])
        oracle = _mapping()
        self.assertEqual(scene, oracle.frame)

    def test_emitted_scene_bakes_rest_resolved_absolute_boxes(self) -> None:
        """D5/#418: baked layout positions equal the REST absolute boxes."""
        emitted = _compile_fixture()
        scene = _load_scene(emitted)
        composer = next(
            node
            for node in scene["frame"]["nodes"]
            if node["type"] == "rounded_rect" and node["x"] == 326.0 and node["y"] == 750.0
        )
        self.assertEqual(composer["width"], 36.0)
        self.assertEqual(composer["height"], 36.0)
        # The auto-layout children bake their REST-resolved boxes verbatim.
        action_one = next(
            node for node in scene["frame"]["nodes"] if node["type"] == "rect" and node["x"] == 36.0
        )
        self.assertEqual((action_one["x"], action_one["y"], action_one["width"], action_one["height"]),
                         (36.0, 636.0, 318.0, 28.0))

    def test_scene_emission_is_deterministic(self) -> None:
        first = _compile_fixture()
        second = _compile_fixture()
        self.assertEqual(first.files, second.files)
        for relpath in (SCENE_FILE, PROTOTYPE_FILE, SCENE_ASSETS_FILE):
            self.assertEqual(_scene_files(first)[relpath], _scene_files(second)[relpath], msg=relpath)

    def test_scene_bundle_module_api_matches_compile_output(self) -> None:
        """The tool-facing emitter produces byte-identical bundle texts."""
        module = importlib.import_module("luvatrix_core.core.figma_scene_emit")
        document, _ = _fixture_root()
        bundle = module.compile_figma_scene(document, frame_id=FIXTURE_FRAME_ID, assets=FIXTURE_ASSETS)
        emitted = _compile_fixture()
        files = _scene_files(emitted)
        self.assertEqual(bundle.scene_text, files[SCENE_FILE])
        self.assertEqual(bundle.prototype_text, files[PROTOTYPE_FILE])
        self.assertEqual(bundle.assets_text, files[SCENE_ASSETS_FILE])
        self.assertTrue(bundle.digest.startswith("SHA256:"))

    def test_committed_example_carries_the_scene_bundle(self) -> None:
        emitted = _compile_fixture()
        for relpath in (SCENE_FILE, PROTOTYPE_FILE, SCENE_ASSETS_FILE):
            committed = EXAMPLE_DIR / relpath
            self.assertTrue(committed.is_file(), f"{relpath} must be committed as the regeneration golden")
            self.assertEqual(
                committed.read_text(encoding="utf-8"),
                _scene_files(emitted)[relpath],
                msg=relpath,
            )

    def test_prototype_carries_the_document_frame_graph(self) -> None:
        prototype = _load_prototype(_compile_fixture())
        self.assertEqual(prototype["version"], 0)
        self.assertEqual(prototype["start_frame_id"], FIXTURE_FRAME_ID)
        frames = {frame["id"]: frame for frame in prototype["frames"]}
        self.assertEqual(
            set(frames),
            {FIXTURE_FRAME_ID, DETAIL_FRAME_ID, OVERLAY_FRAME_ID},
            "canvas child frames are the prototype's frame graph",
        )
        main_frame = frames[FIXTURE_FRAME_ID]
        self.assertEqual((main_frame["x"], main_frame["y"]), (0.0, 0.0))
        self.assertEqual((main_frame["width"], main_frame["height"]), (390.0, 844.0))
        detail = frames[DETAIL_FRAME_ID]
        self.assertEqual((detail["x"], detail["y"]), (390.0, 0.0))

    def test_hit_nodes_bake_canvas_boxes_for_interactive_nodes_only(self) -> None:
        prototype = _load_prototype(_compile_fixture())
        frames = {frame["id"]: frame for frame in prototype["frames"]}
        hit_by_frame = {
            frame_id: {node["node_id"]: node for node in frame["hit_nodes"]}
            for frame_id, frame in frames.items()
        }
        self.assertEqual(set(hit_by_frame[FIXTURE_FRAME_ID]), MAIN_HIT_NODE_IDS)
        self.assertEqual(set(hit_by_frame[DETAIL_FRAME_ID]), {"6492:42021"})
        self.assertEqual(set(hit_by_frame[OVERLAY_FRAME_ID]), {"6492:42022"})
        composer_hit = hit_by_frame[FIXTURE_FRAME_ID][COMPOSER_INSTANCE_ID]
        self.assertEqual(composer_hit["instance_id"], COMPOSER_INSTANCE_ID)
        self.assertEqual(
            (composer_hit["x"], composer_hit["y"], composer_hit["width"], composer_hit["height"]),
            (326.0, 750.0, 36.0, 36.0),
            "hit boxes are canvas coordinates (the Figma absoluteBoundingBox space)",
        )
        greeting_hit = hit_by_frame[FIXTURE_FRAME_ID]["6492:42110"]
        self.assertNotIn("instance_id", greeting_hit)
        self.assertEqual(
            (greeting_hit["x"], greeting_hit["y"], greeting_hit["width"], greeting_hit["height"]),
            (24.0, 84.0, 342.0, 24.0),
        )
        back_hit = hit_by_frame[DETAIL_FRAME_ID]["6492:42021"]
        self.assertEqual(
            (back_hit["x"], back_hit["y"]),
            (414.0, 56.0),
            "detail-frame hit boxes stay canvas-absolute",
        )
        all_ids = [node["node_id"] for frame in frames.values() for node in frame["hit_nodes"]]
        self.assertEqual(len(all_ids), len(set(all_ids)), "hit node ids are globally unique")

    def test_entries_transcribe_every_doc_interaction_in_wire_shape(self) -> None:
        prototype = _load_prototype(_compile_fixture())
        entries = prototype["entries"]
        by_key = {(entry["node_id"], entry["trigger"]): entry for entry in entries}
        self.assertEqual(len(entries), 10)

        hover = by_key[(COMPOSER_INSTANCE_ID, "on_hover")]
        self.assertEqual(
            hover["actions"],
            [{"type": "node", "navigation": "change_to", "destination_id": "6492:5011"}],
        )
        click = by_key[(COMPOSER_INSTANCE_ID, "on_click")]
        self.assertEqual(
            click["actions"],
            [{"type": "node", "navigation": "change_to", "destination_id": "6492:5012"}],
        )
        key = by_key[(COMPOSER_INSTANCE_ID, "key_down")]
        self.assertEqual(key["key_codes"], ["space"])
        self.assertEqual(
            key["actions"],
            [{"type": "node", "navigation": "change_to", "destination_id": "6492:5012"}],
        )
        navigate = by_key[("6492:42100", "on_click")]
        self.assertEqual(
            navigate["actions"],
            [
                {
                    "type": "node",
                    "navigation": "navigate",
                    "destination_id": DETAIL_FRAME_ID,
                    "transition": {"easing": "SMART_ANIMATE", "duration_ms": 300.0},
                }
            ],
        )
        overlay = by_key[("6492:42131", "on_click")]
        self.assertEqual(
            overlay["actions"],
            [{"type": "node", "navigation": "overlay", "destination_id": OVERLAY_FRAME_ID}],
        )
        back = by_key[("6492:42021", "on_click")]
        self.assertEqual(
            back["actions"],
            [{"type": "node", "navigation": "back", "destination_id": None}],
        )
        close = by_key[("6492:42022", "on_click")]
        self.assertEqual(
            close["actions"],
            [{"type": "node", "navigation": "close_overlay", "destination_id": None}],
        )
        variables = by_key[("6492:42110", "on_click")]
        self.assertEqual(
            variables["actions"],
            [
                {"type": "set_variable", "variable_id": "VariableID:demo/badge-on", "value": True},
                {"type": "conditional", "conditional_id": "cond-badge"},
            ],
        )
        press = by_key[("6492:42170", "on_press")]
        self.assertEqual(
            press["actions"],
            [{"type": "node", "navigation": "change_to", "destination_id": "6492:5012"}],
        )
        url = by_key[("6492:42180", "on_click")]
        self.assertEqual(url["actions"], [{"type": "url", "url": "https://example.test"}])

    def test_conditionals_table_transcribes_resolved_branches(self) -> None:
        prototype = _load_prototype(_compile_fixture())
        self.assertEqual(len(prototype["conditionals"]), 1)
        rule = prototype["conditionals"][0]
        self.assertEqual(rule["id"], "cond-badge")
        self.assertEqual(rule["expression_variable_id"], "VariableID:demo/badge-on")
        self.assertEqual(
            rule["then_actions"],
            [{"type": "set_variable", "variable_id": "VariableID:demo/badge-log", "value": "seen"}],
        )
        self.assertEqual(
            rule["else_actions"],
            [{"type": "set_variable", "variable_id": "VariableID:demo/badge-log", "value": "skipped"}],
        )

    def test_variant_groups_cover_the_managed_instance_only(self) -> None:
        prototype = _load_prototype(_compile_fixture())
        frames = {frame["id"]: frame for frame in prototype["frames"]}
        main_variants = frames[FIXTURE_FRAME_ID]["variants"]
        groups = {(group["instance_id"], group["variant_id"]) for group in main_variants}
        self.assertEqual(
            groups,
            {
                (COMPOSER_INSTANCE_ID, "6492:5010"),
                (COMPOSER_INSTANCE_ID, "6492:5011"),
                (COMPOSER_INSTANCE_ID, "6492:5012"),
            },
            "the composer's default plus every change_to target is baked",
        )
        for other_id, frame in frames.items():
            if other_id == FIXTURE_FRAME_ID:
                continue
            self.assertEqual(frame.get("variants", []), [], msg=other_id)
        self.assertEqual(
            prototype["variant_selections"],
            [{"instance_id": COMPOSER_INSTANCE_ID, "variant_id": "6492:5010"}],
            "unmanaged instances (the repeat rows) stay base-baked and unselected",
        )

    def test_base_nodes_exclude_the_managed_slice_and_groups_keep_its_z(self) -> None:
        """base = oracle minus the composer slice; group z's = the slice's z's."""
        prototype = _load_prototype(_compile_fixture())
        main_frame = next(f for f in prototype["frames"] if f["id"] == FIXTURE_FRAME_ID)

        plan = _plan()
        composer_paints = [paint for paint in plan.paints if paint.origin_id == COMPOSER_INSTANCE_ID]
        base_paints = [paint for paint in plan.paints if paint.origin_id != COMPOSER_INSTANCE_ID]
        self.assertTrue(composer_paints, "the composer slice must exist in the walk")

        from luvatrix_core.core.scene_format import node_to_dict

        self.assertEqual(
            main_frame["base_nodes"],
            [node_to_dict(ClearNode(color_rgba=plan.clear_color))]
            + [node_to_dict(paint.node) for paint in base_paints],
        )
        default_group = next(
            group
            for group in main_frame["variants"]
            if group["variant_id"] == "6492:5010"
        )
        self.assertEqual(
            default_group["nodes"],
            [node_to_dict(paint.node) for paint in composer_paints],
            "the default group re-bases the inline slice (frame-local, z preserved)",
        )

    def test_scene_assets_manifest_references_ids_without_payloads(self) -> None:
        emitted = _compile_fixture()
        scene = _load_scene(emitted)
        manifest = _load_scene_assets(emitted)
        referenced = {
            node["image_id"] for node in scene["frame"]["nodes"] if node["type"] == "image"
        }
        self.assertEqual(
            referenced,
            {"assets/icons/list-checks.svg", "assets/baked/unmanifested_logo-6492_42190.svg"},
        )
        entries = {entry["asset_id"] for entry in manifest["assets"]}
        self.assertEqual(referenced, entries)
        by_asset = {entry["asset_id"]: entry for entry in manifest["assets"]}
        self.assertEqual(by_asset["assets/icons/list-checks.svg"]["source"], "manifest")
        self.assertEqual(by_asset["assets/icons/list-checks.svg"]["node_ids"], ["6492:42140"])
        self.assertEqual(by_asset["assets/baked/unmanifested_logo-6492_42190.svg"]["source"], "baked")
        for relpath in (SCENE_FILE, PROTOTYPE_FILE, SCENE_ASSETS_FILE):
            text = _scene_files(emitted)[relpath]
            self.assertNotIn(".ttf", text, msg=relpath)
            self.assertNotIn(".otf", text, msg=relpath)
            text.encode("utf-8")
        for node in scene["frame"]["nodes"]:
            if node["type"] == "image":
                self.assertEqual(
                    set(node),
                    {"type", "image_id", "x", "y", "width", "height", "z_index"},
                    "image nodes travel by id only — payload bytes are never inlined",
                )

    def test_emitted_scene_presents_through_the_rust_bridge(self) -> None:
        try:
            import luvatrix_core._runtime_bridge  # noqa: F401
        except ImportError:
            self.skipTest("the rust bridge extension is not built in this checkout")

        if not os.environ.get("LUVATRIX_FONT_DIRS", "").strip():
            self.skipTest(
                "LUVATRIX_FONT_DIRS not set (FFL fonts stay store-side per D3; "
                "the present contract runs wherever fonts are configured)"
            )

        gate_spec = importlib.util.spec_from_file_location(
            "figma_parity_gate_scene_present", ROOT / "tools" / "figma_parity_gate.py"
        )
        gate = importlib.util.module_from_spec(gate_spec)
        sys.modules[gate_spec.name] = gate
        gate_spec.loader.exec_module(gate)

        from luvatrix_core.core.scene_format import loads_document

        emitted = _compile_fixture()
        frame = loads_document(_scene_files(emitted)[SCENE_FILE])
        first = gate.render_frame_rust(frame)
        second = gate.render_frame_rust(frame)
        self.assertNotEqual(first.checksum, 0)
        self.assertEqual(first.checksum, second.checksum, "the emitted scene presents deterministically")
        self.assertTrue(first.adapter, "the rust lane reports its adapter")
        import numpy as np

        distinct = len(set(first.rgba[..., :3].tobytes()))
        self.assertGreater(distinct, 4, "the presented frame is demonstrably non-blank")

    def test_secondary_frame_vectors_bake_into_image_draws(self) -> None:
        """Every emitted frame's unmanifested vectors bake, not just the primary's.

        The prototype plans every canvas child frame; a secondary frame's
        warn+skip vector must become a deterministic baked image draw and
        flow through the asset manifest exactly like the primary's, or the
        emitted bundle would silently drop content with no diagnostic.
        """
        document_data = {
            "name": "Secondary bake",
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
                        "prototypeStartNodeID": "f:1",
                        "children": [
                            _node(
                                "f:1", "Home", "FRAME", 0, 0, 200, 200,
                                fills=[_solid("#fafaf9")],
                                children=[
                                    _node("n:1", "card", "FRAME", 8, 8, 100, 40,
                                          fills=[_solid("#ffffff")], cornerRadius=6),
                                ],
                            ),
                            _node(
                                "f:2", "Away", "FRAME", 200, 0, 200, 200,
                                fills=[_solid("#fafaf9")],
                                children=[
                                    _node("n:vec", "sparkle", "VECTOR", 216, 16, 24, 24,
                                          fills=[_solid("#262b27")]),
                                ],
                            ),
                        ],
                    }
                ],
            },
        }
        document = parse_figma_document(document_data)
        module = importlib.import_module("luvatrix_core.core.figma_scene_emit")
        bundle = module.compile_figma_scene(document, frame_id="f:1")
        prototype = json.loads(bundle.prototype_text)
        frames = {frame["id"]: frame for frame in prototype["frames"]}
        self.assertIn("f:2", frames)
        image_ids = [
            node["image_id"]
            for node in frames["f:2"]["base_nodes"]
            if node["type"] == "image"
        ]
        self.assertEqual(
            image_ids,
            ["assets/baked/sparkle-n_vec.svg"],
            "a secondary frame's unmanifested vector must paint as its baked image draw",
        )
        manifest = json.loads(bundle.assets_text)
        by_asset = {entry["asset_id"]: entry for entry in manifest["assets"]}
        self.assertEqual(by_asset["assets/baked/sparkle-n_vec.svg"]["source"], "baked")
        self.assertEqual(by_asset["assets/baked/sparkle-n_vec.svg"]["node_ids"], ["n:vec"])
        # The primary frame stays untouched by the secondary frame's bake.
        self.assertEqual(
            [node for node in frames["f:1"]["base_nodes"] if node["type"] == "image"],
            [],
        )

    def test_trigger_and_navigation_wire_battery(self) -> None:
        """One synthetic doc exercising the full trigger + action vocabulary."""
        module = importlib.import_module("luvatrix_core.core.figma_scene_emit")
        actions = {
            "ON_CLICK": [
                _node_action("NAVIGATE", "f:1"),
                _node_action("BACK"),
                _node_action("SWAP", "f:2"),
                _node_action("OVERLAY", "f:3"),
                _node_action("CLOSE_OVERLAY"),
                _node_action("SCROLL_TO", "f:1"),
                _node_action("CHANGE_TO", "c:2"),
                _node_action("MOON_WALK", "f:1"),
            ],
            "ON_HOVER": [_change_to("c:2")],
            "ON_PRESS": [_change_to("c:2")],
            "ON_DRAG": [_node_action("NAVIGATE", "f:2")],
            "MOUSE_ENTER": [_change_to("c:2")],
            "MOUSE_LEAVE": [_change_to("c:2")],
            "ON_KEY_DOWN": [_node_action("NAVIGATE", "f:2")],
            "AFTER_TIMEOUT": [_node_action("BACK")],
        }
        children = [
            _node(
                f"n:{index}",
                f"trigger {index}",
                "FRAME",
                10 * index,
                0,
                20,
                20,
                fills=[_solid("#ffffff")],
                interactions=[_interaction(trigger, *acts)],
            )
            for index, (trigger, acts) in enumerate(actions.items())
        ]
        document_data = {
            "name": "Wire battery",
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
                        "prototypeStartNodeID": "f:1",
                        "children": [
                            _node("f:1", "Home", "FRAME", 0, 0, 200, 200,
                                  fills=[_solid("#fafaf9")], children=children),
                            _node("f:2", "Away", "FRAME", 200, 0, 200, 200,
                                  fills=[_solid("#fafaf9")], children=[]),
                            _node("f:3", "Sheet", "FRAME", 50, 50, 100, 100,
                                  fills=[_solid("#ffffff")], children=[]),
                            _node("c:1", "State=Default", "COMPONENT", 1000, 0, 20, 20,
                                  fills=[_solid("#ffffff")], children=[]),
                            _node("c:2", "State=Hover", "COMPONENT", 1000, 40, 20, 20,
                                  fills=[_solid("#ebeceb")], children=[]),
                            _node("c:0", "sets", "COMPONENT_SET", 1000, 0, 100, 100,
                                  children=[]),
                        ],
                    }
                ],
            },
            "components": {
                "c:1": {"key": "k1", "name": "State=Default", "componentSetId": "c:0"},
                "c:2": {"key": "k2", "name": "State=Hover", "componentSetId": "c:0"},
            },
            "componentSets": {"c:0": {"key": "s0", "name": "sets"}},
        }
        document = parse_figma_document(document_data)
        bundle = module.compile_figma_scene(document, frame_id="f:1")
        prototype = json.loads(bundle.prototype_text)
        by_trigger = {entry["trigger"]: entry for entry in prototype["entries"]}
        self.assertEqual(
            set(by_trigger),
            {"on_click", "on_hover", "on_press", "on_drag", "mouse_enter",
             "mouse_leave", "key_down", "after_timeout"},
        )
        navigations = [action["navigation"] for action in by_trigger["on_click"]["actions"]]
        self.assertEqual(
            navigations,
            ["navigate", "back", "swap", "overlay", "close_overlay",
             "scroll_to", "change_to", "MOON_WALK"],
            "unknown navigations transcribe verbatim for the runtime's warn-and-no-op",
        )

    def test_non_scalar_variable_values_are_rejected(self) -> None:
        module = importlib.import_module("luvatrix_core.core.figma_scene_emit")
        document_data = {
            "name": "Bad variable",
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
                        "prototypeStartNodeID": "f:1",
                        "children": [
                            _node(
                                "f:1", "Home", "FRAME", 0, 0, 100, 100,
                                fills=[_solid("#fafaf9")],
                                children=[
                                    _node(
                                        "n:1", "chip", "FRAME", 0, 0, 20, 20,
                                        fills=[_solid("#ffffff")],
                                        interactions=[
                                            _interaction(
                                                "ON_CLICK",
                                                {
                                                    "type": "SET_VARIABLE",
                                                    "variableId": "bad",
                                                    "variableValue": {"alias": "nope"},
                                                },
                                            )
                                        ],
                                    )
                                ],
                            ),
                        ],
                    }
                ],
            },
        }
        document = parse_figma_document(document_data)
        with self.assertRaises(module.FigmaSceneEmitError):
            module.compile_figma_scene(document, frame_id="f:1")


if __name__ == "__main__":
    unittest.main()