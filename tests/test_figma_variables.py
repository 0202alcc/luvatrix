"""Figma variable snapshot tests (figma-8 follow-up).

Fixtures are hand-derived from Alec's refreshed variables snapshot
(internal/figma/variables-snapshot-with-ids.json): real ids, names,
resolved values, and alias shapes from the Badge, Theme, Typography,
Size, and Primitives collections, trimmed to the schema surface the
parser consumes. The variable ids and resolved token values are public
design identifiers, not credentials; the read-only Figma token never
appears here. All assertions are numeric/state only.
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_document import parse_figma_document
from luvatrix_core.core.figma_components import build_component_library
from luvatrix_core.core.figma_interactions import InteractionEngine, InteractionEvent
from luvatrix_core.core.figma_variables import (
    FigmaVariableError,
    ResolvedVariable,
    VariableSnapshot,
    VariableStore,
    parse_variable_snapshot,
)

# Real ids from the refreshed snapshot (Design system | v1.1 library).
_V_SURFACE_PRIMARY = "VariableID:3b111321a37f62a6f97acd631cfee24352c5c411/10064:1622"
_V_TEXT_DEFAULT = "VariableID:2204ce12ebacb03c9aa5c862f6ad167249175e01/10064:1570"
_V_BACKGROUND_DEFAULT = "VariableID:f4b449f7b96e82e813ca32be49609a32f602d618/10064:1290"
_V_BACKGROUND_ALPHA = "VariableID:f86eea61506b0577c568eb76b13525cd52c5e44d/10895:10"
_V_BADGE_BACKGROUND = "VariableID:03545d99b291c47775db783d63875933b4a45073/10895:476"
_V_BADGE_CONTENT = "VariableID:fd4a9ead03481e813be58d6cc221470814902218/10895:477"
_V_WEIGHT_NORMAL = "VariableID:03ceaa8715e78b6b1312b97a39f073fcfaab43ca/117:326"
_V_FONT_SANS = "VariableID:0d636c58a63123a1e6728bbffd87aafb7e2e8261/8504:1962"
_V_RADIUS_HALF_REM = "VariableID:28aaef4277801424e2177e42c41f45d8cd8df738/8503:1683"
_V_GAP_2 = "VariableID:0749d0ebc2c29cf1be2ccd7260de600cedf7516d/8503:1661"
_V_OFF_WHITE_100 = "VariableID:976fbdcf734d6d87f189f45e4f9c83675ec75ebd/10064:1654"
_V_TEXT_WHITE = "VariableID:c4b6d1fc52be9de7d6ce11a710949d47c0df02c9/10064:1686"

_C_BADGE = "VariableCollectionId:2c1929c9f9b58ae0667525e27a277df183c04faf/10895:475"
_C_THEME = "VariableCollectionId:25980a5c3540988cc6ba6d040d3901e68c5a808d/9369:315"
_C_TYPOGRAPHY = "VariableCollectionId:8069e631bc9dafcc4aea5d166090ee029a3a66ca/117:341"
_C_SIZE = "VariableCollectionId:b2d27aa18b4afd50eea15d8d77d9bed3d5f2d3b4/7:161"
_C_PRIMITIVES = "VariableCollectionId:dfae0aaf60594509b255a3a4421693e6e4cb3231/8494:400"

_SHORT_TEXT_DEFAULT = "2204ce12ebacb03c9aa5c862f6ad167249175e01/10064"
_SHORT_BADGE_CONTENT = "fd4a9ead03481e813be58d6cc221470814902218/10895"


def _color(r: float, g: float, b: float, a: float = 1.0) -> dict[str, object]:
    return {"r": r, "g": g, "b": b, "a": a}


def _alias(target: str, name: str, collection: str, opacity: int | None = None) -> dict[str, object]:
    out: dict[str, object] = {"id": target, "name": name, "collection": collection}
    if opacity is not None:
        out["opacityPercent"] = opacity
    return out


def _entry(mode_name: str, *, value=None, alias=None, resolved=None) -> dict[str, object]:
    out: dict[str, object] = {"modeName": mode_name}
    if value is not None:
        out["value"] = value
    if alias is not None:
        out["alias"] = alias
    if resolved is not None:
        out["resolved"] = resolved
    return out


def _variable(var_id: str, name: str, resolved_type: str, collection_id: str, collection_name: str, values_by_mode: dict[str, object]) -> dict[str, object]:
    ref_id = var_id.split(":", 1)[1]
    if ref_id.count("/") == 1 and ":" in ref_id.split("/")[1]:
        ref_id = ref_id.rsplit(":", 1)[0]
    return {
        "id": var_id,
        "refId": ref_id,
        "name": name,
        "resolvedType": resolved_type,
        "collection": {"id": collection_id, "name": collection_name},
        "valuesByMode": values_by_mode,
    }


def _snapshot() -> dict[str, object]:
    badge_modes = [
        {"modeId": "9367:0", "name": "Brand"},
        {"modeId": "9367:1", "name": "Accent"},
        {"modeId": "9367:2", "name": "White"},
        {"modeId": "9875:0", "name": "Active"},
        {"modeId": "9367:3", "name": "Red"},
        {"modeId": "9367:4", "name": "Green"},
        {"modeId": "9367:5", "name": "Slate"},
        {"modeId": "9367:6", "name": "Yellow"},
        {"modeId": "9367:7", "name": "Cyan"},
        {"modeId": "9367:8", "name": "Purple"},
    ]
    collections = {
        _C_BADGE: {"id": _C_BADGE, "name": "Badge", "defaultModeId": "9367:0", "modes": badge_modes},
        _C_THEME: {
            "id": _C_THEME,
            "name": "Theme",
            "defaultModeId": "4:1",
            "modes": [{"modeId": "4:1", "name": "Light"}, {"modeId": "4:2", "name": "Dark"}],
        },
        _C_TYPOGRAPHY: {"id": _C_TYPOGRAPHY, "name": "Typography", "defaultModeId": "7:3", "modes": [{"modeId": "7:3", "name": "Value"}]},
        _C_SIZE: {"id": _C_SIZE, "name": "Size", "defaultModeId": "7:2", "modes": [{"modeId": "7:2", "name": "Mode 1"}]},
        _C_PRIMITIVES: {"id": _C_PRIMITIVES, "name": "Primitives", "defaultModeId": "115:0", "modes": [{"modeId": "115:0", "name": "Mode 1"}]},
    }
    variables = {
        _V_SURFACE_PRIMARY: _variable(
            _V_SURFACE_PRIMARY, "Surface/primary", "COLOR", _C_THEME, "Theme",
            {
                "4:1": _entry("Light", alias=_alias("VariableID:895f5eb4c2b9afe9398a8059d2aabb596deb5cd6/10064:1672", "Primary/Solid/800", "Primitives"),
                              resolved={"value": _color(0.4118, 0.6039, 0.5373), "hex": "#699a89", "chain": ["Primary/Solid/800"]}),
                "4:2": _entry("Dark", alias=_alias("VariableID:13b8589c96321deb3f26de49f085a75195642611/10064:1674", "Primary/Solid/950", "Primitives"),
                              resolved={"value": _color(0.2824, 0.5059, 0.4275), "hex": "#48816d", "chain": ["Primary/Solid/950"]}),
            },
        ),
        _V_TEXT_DEFAULT: _variable(
            _V_TEXT_DEFAULT, "Text/text-default", "COLOR", _C_THEME, "Theme",
            {
                "4:1": _entry("Light", alias=_alias("VariableID:d61ea5b73994f264b22a6ed43e5e1da1df9bea63/10064:1640", "Black/Solid/800", "Primitives"),
                              resolved={"value": _color(0.149, 0.1686, 0.1529), "hex": "#262b27", "chain": ["Black/Solid/800"]}),
                "4:2": _entry("Dark", alias=_alias("VariableID:698dd5bc928fadeb403ffae75ed61882538c0c13/10064:1655", "Off white/200", "Primitives"),
                              resolved={"value": _color(0.9451, 0.9451, 0.9176), "hex": "#f1f1ea", "chain": ["Off white/200"]}),
            },
        ),
        _V_BACKGROUND_DEFAULT: _variable(
            _V_BACKGROUND_DEFAULT, "Background/default", "COLOR", _C_THEME, "Theme",
            {
                "4:1": _entry("Light", alias=_alias(_V_OFF_WHITE_100, "Off white/100", "Primitives"),
                              resolved={"value": _color(0.9804, 0.9804, 0.9765), "hex": "#fafaf9", "chain": ["Off white/100"]}),
                "4:2": _entry("Dark", alias=_alias("VariableID:5654bb8406cec968322f4dd2be0b1f3b4f6a4b4f/10064:1641", "Black/Solid/950", "Primitives"),
                              resolved={"value": _color(0.098, 0.1137, 0.102), "hex": "#191d1a", "chain": ["Black/Solid/950"]}),
            },
        ),
        _V_BACKGROUND_ALPHA: _variable(
            _V_BACKGROUND_ALPHA, "Background/alpha", "COLOR", _C_THEME, "Theme",
            {
                "4:1": _entry("Light", alias=_alias(_V_OFF_WHITE_100, "Off white/100", "Primitives", opacity=0),
                              resolved={"value": _color(0.9804, 0.9804, 0.9765, 0.0), "hex": "#fafaf900", "chain": ["Off white/100"]}),
                "4:2": _entry("Dark", alias=_alias("VariableID:5654bb8406cec968322f4dd2be0b1f3b4f6a4b4f/10064:1641", "Black/Solid/950", "Primitives", opacity=0),
                              resolved={"value": _color(0.098, 0.1137, 0.102, 0.0), "hex": "#191d1a00", "chain": ["Black/Solid/950"]}),
            },
        ),
        _V_TEXT_WHITE: _variable(
            _V_TEXT_WHITE, "Text/text-white", "COLOR", _C_THEME, "Theme",
            {
                "4:1": _entry("Light", alias=_alias("VariableID:5654bb8406cec968322f4dd2be0b1f3b4f6a4b4f/10064:1643", "Off white/50", "Primitives"),
                              resolved={"value": _color(1.0, 1.0, 1.0), "hex": "#ffffff", "chain": ["Off white/50"]}),
                "4:2": _entry("Dark", alias=_alias("VariableID:5654bb8406cec968322f4dd2be0b1f3b4f6a4b4f/10064:1643", "Off white/50", "Primitives"),
                              resolved={"value": _color(1.0, 1.0, 1.0), "hex": "#ffffff", "chain": ["Off white/50"]}),
            },
        ),
        _V_BADGE_BACKGROUND: _variable(
            _V_BADGE_BACKGROUND, "Primary/badgeBackground", "COLOR", _C_BADGE, "Badge",
            {
                "9367:0": _entry("Brand", alias=_alias(_V_SURFACE_PRIMARY, "Surface/primary", "Theme"),
                                resolved={"value": _color(0.4118, 0.6039, 0.5373), "hex": "#699a89", "chain": ["Surface/primary", "Primary/Solid/800"]}),
                "9367:1": _entry("Accent", alias=_alias("VariableID:6e9eb4f292e78b32f8e53e5b50e7b700e4418b0f/10064:1595", "Surface/accent", "Theme"),
                                resolved={"value": _color(0.9451, 0.9451, 0.9176), "hex": "#f1f1ea", "chain": ["Surface/accent", "Off white/200"]}),
            },
        ),
        _V_BADGE_CONTENT: _variable(
            _V_BADGE_CONTENT, "Primary/badgeContent", "COLOR", _C_BADGE, "Badge",
            {
                "9367:0": _entry("Brand", alias=_alias(_V_TEXT_WHITE, "Text/text-white", "Theme"),
                                resolved={"value": _color(1.0, 1.0, 1.0), "hex": "#ffffff", "chain": ["Text/text-white", "Off white/50"]}),
                "9367:1": _entry("Accent", alias=_alias(_V_TEXT_DEFAULT, "Text/text-default", "Theme"),
                                resolved={"value": _color(0.149, 0.1686, 0.1529), "hex": "#262b27", "chain": ["Text/text-default", "Black/Solid/800"]}),
            },
        ),
        _V_WEIGHT_NORMAL: _variable(
            _V_WEIGHT_NORMAL, "Weight/Font Normal", "FLOAT", _C_TYPOGRAPHY, "Typography",
            {"7:3": _entry("Value", value=400)},
        ),
        _V_FONT_SANS: _variable(
            _V_FONT_SANS, "Fonts/Font Sans", "STRING", _C_TYPOGRAPHY, "Typography",
            {"7:3": _entry("Value", value="Switzer")},
        ),
        _V_RADIUS_HALF_REM: _variable(
            _V_RADIUS_HALF_REM, "Radius/Rounded 0,5rem", "FLOAT", _C_SIZE, "Size",
            {"7:2": _entry("Mode 1", value=8)},
        ),
        _V_GAP_2: _variable(
            _V_GAP_2, "Gap/gap-2", "FLOAT", _C_SIZE, "Size",
            {"7:2": _entry("Mode 1", value=8)},
        ),
    }
    alias_targets = {
        _V_OFF_WHITE_100: {
            "id": _V_OFF_WHITE_100,
            "refId": "976fbdcf734d6d87f189f45e4f9c83675ec75ebd/10064",
            "name": "Off white/100",
            "resolvedType": "COLOR",
            "collection": {"id": _C_PRIMITIVES, "name": "Primitives"},
            "valuesByMode": {"115:0": {"modeName": "Mode 1", "value": _color(0.9804, 0.9804, 0.9765), "hex": "#fafaf9"}},
        },
    }
    return {
        "schemaVersion": 1,
        "fileKey": "fixture-file",
        "variables": variables,
        "aliasTargets": alias_targets,
        "collections": collections,
        "refIndex": {
            _SHORT_TEXT_DEFAULT: [_V_TEXT_DEFAULT],
            _SHORT_BADGE_CONTENT: [_V_BADGE_CONTENT],
        },
        "unresolved": [],
    }


def _store() -> VariableStore:
    return VariableStore(parse_variable_snapshot(_snapshot()))


class VariableSnapshotParseTests(unittest.TestCase):
    def test_parse_merges_variables_and_alias_targets(self) -> None:
        parsed: VariableSnapshot = parse_variable_snapshot(_snapshot())

        self.assertIn(_V_SURFACE_PRIMARY, parsed.variables)
        self.assertIn(_V_OFF_WHITE_100, parsed.variables)
        off_white = parsed.variables[_V_OFF_WHITE_100]
        self.assertEqual(off_white.name, "Off white/100")
        self.assertEqual(off_white.collection_name, "Primitives")

    def test_parse_collections_modes_and_defaults(self) -> None:
        parsed = parse_variable_snapshot(_snapshot())

        badge = parsed.collections[_C_BADGE]
        self.assertEqual(badge.name, "Badge")
        self.assertEqual(len(badge.modes), 10)
        self.assertEqual(badge.default_mode_id, "9367:0")
        theme = parsed.collections[_C_THEME]
        self.assertEqual([m[1] for m in theme.modes], ["Light", "Dark"])
        self.assertEqual(theme.default_mode_id, "4:1")

    def test_parse_rejects_non_object(self) -> None:
        with self.assertRaises(FigmaVariableError):
            parse_variable_snapshot(["nope"])


class VariableResolutionTests(unittest.TestCase):
    def test_resolve_float_and_string_typography(self) -> None:
        store = _store()

        self.assertEqual(store.number(_V_WEIGHT_NORMAL), 400.0)
        self.assertEqual(store.string(_V_FONT_SANS), "Switzer")

    def test_resolve_size_literals(self) -> None:
        store = _store()

        self.assertEqual(store.number(_V_RADIUS_HALF_REM), 8.0)
        self.assertEqual(store.number(_V_GAP_2), 8.0)

    def test_resolve_color_alias_chain_with_fallback(self) -> None:
        store = _store()

        resolved = store.resolve(_V_BADGE_BACKGROUND)

        self.assertIsInstance(resolved, ResolvedVariable)
        self.assertEqual(resolved.hex_color, "#699A89")
        self.assertIn("Surface/primary", resolved.chain)
        # The alias target (Surface/primary) resolves through the alias
        # chain to its pre-resolved Light value.
        self.assertEqual(store.hex_color(_V_SURFACE_PRIMARY), "#699A89")

    def test_short_refs_resolve_via_ref_index(self) -> None:
        store = _store()

        self.assertEqual(store.resolve(_SHORT_BADGE_CONTENT).hex_color, "#FFFFFF")
        self.assertEqual(store.resolve(_SHORT_TEXT_DEFAULT).hex_color, "#262B27")
        self.assertEqual(store.normalize_first(_SHORT_BADGE_CONTENT), _V_BADGE_CONTENT)

    def test_opacity_alias_multiplies_target_alpha(self) -> None:
        store = _store()

        resolved = store.resolve(_V_BACKGROUND_ALPHA)

        # Off white/100 alpha (1.0) x opacityPercent 0 -> 0.
        self.assertEqual(resolved.color.a, 0.0)
        self.assertEqual(resolved.hex_color, "#FAFAF900")

    def test_default_mode_resolution_badge_brand(self) -> None:
        store = _store()

        # Brand mode aliases Text/text-white (in the fixture) whose Light
        # entry resolves #FFFFFF.
        self.assertEqual(store.hex_color(_V_BADGE_CONTENT), "#FFFFFF")
        resolved = store.resolve(_V_BADGE_CONTENT)
        self.assertIn("Text/text-white", resolved.chain)

    def test_theme_light_dark_switch(self) -> None:
        store = _store()

        self.assertEqual(store.hex_color(_V_TEXT_DEFAULT), "#262B27")
        self.assertEqual(store.mode("Theme"), ("4:1", "Light"))

        store.set_mode("Theme", "Dark")

        self.assertEqual(store.mode("Theme"), ("4:2", "Dark"))
        self.assertEqual(store.hex_color(_V_TEXT_DEFAULT), "#F1F1EA")
        self.assertEqual(store.hex_color(_V_BACKGROUND_DEFAULT), "#191D1A")

    def test_theme_switch_flows_through_badge_alias_chain(self) -> None:
        store = _store()

        self.assertEqual(store.hex_color(_V_BADGE_BACKGROUND), "#699A89")
        store.set_mode("Theme", "Dark")
        # Brand badge background aliases Surface/primary, whose selected
        # Theme mode is now Dark -> #48816D.
        self.assertEqual(store.hex_color(_V_BADGE_BACKGROUND), "#48816D")

    def test_set_mode_by_id_and_unknown_mode_raises(self) -> None:
        store = _store()

        store.set_mode(_C_THEME, "4:2")
        self.assertEqual(store.mode("Theme"), ("4:2", "Dark"))
        with self.assertRaises(FigmaVariableError):
            store.set_mode("Theme", "Noon")

    def test_unknown_ref_raises(self) -> None:
        store = _store()

        with self.assertRaises(FigmaVariableError):
            store.resolve("VariableID:0000000000000000000000000000000000000000/0:1")
        with self.assertRaises(FigmaVariableError):
            store.normalize_first("ffffffffffffffffffffffffffffffffffffffff/0")


class EngineVariableIntegrationTests(unittest.TestCase):
    def _document(self) -> dict[str, object]:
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
                                                        "variableId": _SHORT_TEXT_DEFAULT,
                                                        "variableValue": "overridden",
                                                    }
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

    def test_set_variable_normalizes_short_refs_through_store(self) -> None:
        document = parse_figma_document(self._document())
        library = build_component_library(document)
        store = _store()
        engine = InteractionEngine(document, library=library, variable_store=store)

        engine.dispatch(InteractionEvent(type="pointer_down", x=60, y=40))
        engine.dispatch(InteractionEvent(type="pointer_up", x=60, y=40))

        # The runtime store is keyed by the FULL id resolved via refIndex.
        self.assertIn(_V_TEXT_DEFAULT, engine.variables)
        self.assertNotIn(_SHORT_TEXT_DEFAULT, engine.variables)

    def test_engine_variable_value_prefers_overrides_then_store(self) -> None:
        document = parse_figma_document(self._document())
        library = build_component_library(document)
        store = _store()
        engine = InteractionEngine(document, library=library, variable_store=store)

        self.assertEqual(engine.variable_value(_V_TEXT_DEFAULT), "#262B27")

        engine.dispatch(InteractionEvent(type="pointer_down", x=60, y=40))
        engine.dispatch(InteractionEvent(type="pointer_up", x=60, y=40))

        self.assertEqual(engine.variable_value(_V_TEXT_DEFAULT), "overridden")

        engine.variables[_V_TEXT_DEFAULT] = "#F1F1EA"
        self.assertEqual(engine.variable_value(_V_TEXT_DEFAULT), "#F1F1EA")

    def test_variable_value_without_store_raises_for_unseen_ids(self) -> None:
        document = parse_figma_document(self._document())
        library = build_component_library(document)
        engine = InteractionEngine(document, library=library)

        with self.assertRaises(FigmaVariableError):
            engine.variable_value(_V_TEXT_DEFAULT)


if __name__ == "__main__":
    unittest.main()