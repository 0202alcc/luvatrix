"""Typed token/theme tests for the Figma variable registry.

The token fixture is a hand-derived slice of the frozen Nomic Platform
v3 main-page variable export: solid colors (6-digit and 8-digit alpha
hex), spacing/radius/width/height/weight/leading numbers (including
fractional border widths), the Switzer font family string, composite
Font(...) typography tokens (token references and literal sizes,
negative letter spacing), and single/multi-layer Effect(...) shadow
tokens. Binding tests run against the figma-1 document model types and
verify the case-insensitive hex finding carried over from figma-1.
"""

from __future__ import annotations

import unittest

from luvatrix_core.core.figma_document import (
    RGBA,
    ShadowEffect,
    SolidPaint,
    Typography,
    parse_figma_document,
)
from luvatrix_core.core.figma_tokens import (
    ColorToken,
    EffectToken,
    FigmaTheme,
    FigmaTokenError,
    FontToken,
    NumberToken,
    StringToken,
    parse_figma_theme,
)


def _token_sheet() -> dict[str, str]:
    return {
        "Background/default": "#fafaf9",
        "Text/text-default": "#262b27",
        "Icon/icon-default": "#262b27",
        "Text/text-subtle": "#2e343099",
        "Border/Primary/default": "#bec0bf",
        "Surface/default": "#ffffff",
        "Icon/icon-active": "#48816d",
        "Fonts/Font Sans": "Switzer",
        "Other/Hitbox": "",
        "Size/Text Xs": "12",
        "Size/Text Sm": "14",
        "Size/Text 2xl": "24",
        "Leading/Leading Tight": "20",
        "Leading/Leading Loose": "32",
        "Weight/Font Normal": "400",
        "Weight/Font Medium": "500",
        "Weight/Font Semibold": "600",
        "Padding/p-2": "8",
        "Padding/p-1,5": "6",
        "Gap/gap-1": "4",
        "Radius/Rounded Medium": "6",
        "Radius/Rounded 0,5rem": "8",
        "Radius/Rounded Full": "9999",
        "Width/W-4": "16",
        "Height/H-8": "32",
        "Width/Sidebar Width": "256",
        "Border/Border 0": "0.5",
        "Text/Extra Small (500)": (
            'Font(family: "Fonts/Font Sans", style: Medium, size: Size/Text Xs, '
            "weight: Weight/Font Medium, lineHeight: Leading/Leading Tight, letterSpacing: 0)"
        ),
        "Text/Small": (
            'Font(family: "Fonts/Font Sans", style: Regular, size: 13, '
            "weight: Weight/Font Normal, lineHeight: Leading/Leading Tight, letterSpacing: 0)"
        ),
        "Headings/Extra Large": (
            'Font(family: "Fonts/Font Sans", style: Semibold, size: Size/Text 2xl, '
            "weight: Weight/Font Semibold, lineHeight: Leading/Leading Loose, letterSpacing: -2)"
        ),
        "Component/Button": (
            'Font(family: "Fonts/Font Sans", style: Medium, size: Size/Text Sm, '
            "weight: Weight/Font Medium, lineHeight: Leading/Leading Tight, letterSpacing: 0)"
        ),
        "General/Shadow Small": (
            "Effect(type: DROP_SHADOW, color: #0000000D, offset: (0, 1), radius: 3, spread: 0)"
        ),
        "General/Shadow Large": (
            "Effect(type: DROP_SHADOW, color: #0000000D, offset: (0, 4), radius: 6, spread: -4); "
            "Effect(type: DROP_SHADOW, color: #0000000D, offset: (0, 10), radius: 15, spread: -3)"
        ),
    }


def _theme() -> FigmaTheme:
    return parse_figma_theme(_token_sheet())


def _rgba_from_hex(hex_color: str) -> RGBA:
    value = hex_color.lstrip("#")
    alpha = int(value[6:8], 16) / 255.0 if len(value) == 8 else 1.0
    return RGBA(
        r=int(value[0:2], 16) / 255.0,
        g=int(value[2:4], 16) / 255.0,
        b=int(value[4:6], 16) / 255.0,
        a=alpha,
    )


def _paint(hex_color: str) -> SolidPaint:
    return SolidPaint(color=_rgba_from_hex(hex_color))


def _shadow(offset_y: float, radius: float, spread: float) -> ShadowEffect:
    return ShadowEffect(
        kind="DROP_SHADOW",
        color=RGBA(0.0, 0.0, 0.0, 13 / 255),
        offset_x=0.0,
        offset_y=offset_y,
        radius=radius,
        spread=spread,
    )


class ThemeParseTests(unittest.TestCase):
    def test_parse_builds_typed_registry(self) -> None:
        theme = _theme()

        self.assertEqual(len(theme.tokens), 33)
        self.assertEqual(len(theme.colors), 7)
        self.assertEqual(len(theme.numbers), 18)
        self.assertEqual(len(theme.strings), 2)
        self.assertEqual(len(theme.fonts), 4)
        self.assertEqual(len(theme.effects), 2)
        self.assertIsInstance(theme.tokens["Text/text-subtle"], ColorToken)
        self.assertIsInstance(theme.tokens["Border/Border 0"], NumberToken)
        self.assertIsInstance(theme.tokens["Fonts/Font Sans"], StringToken)
        self.assertIsInstance(theme.tokens["Headings/Extra Large"], FontToken)
        self.assertIsInstance(theme.tokens["General/Shadow Large"], EffectToken)

    def test_color_tokens_parse_alpha_hex(self) -> None:
        theme = _theme()

        subtle = theme.colors["Text/text-subtle"]
        self.assertEqual(subtle.hex_color, "#2e343099")
        self.assertAlmostEqual(subtle.rgba.a, 153 / 255)
        active = theme.colors["Icon/icon-active"]
        self.assertEqual(active.hex_color, "#48816d")
        self.assertEqual(active.rgba.a, 1.0)

    def test_number_tokens_parse_int_and_float(self) -> None:
        theme = _theme()

        self.assertEqual(theme.numbers["Width/Sidebar Width"].value, 256.0)
        self.assertEqual(theme.numbers["Border/Border 0"].value, 0.5)
        self.assertEqual(theme.numbers["Radius/Rounded Full"].value, 9999.0)
        self.assertEqual(theme.numbers["Padding/p-1,5"].value, 6.0)

    def test_string_tokens_parse_family_and_empty(self) -> None:
        theme = _theme()

        self.assertEqual(theme.strings["Fonts/Font Sans"].value, "Switzer")
        self.assertEqual(theme.strings["Other/Hitbox"].value, "")

    def test_font_tokens_resolve_nested_references(self) -> None:
        theme = _theme()

        heading = theme.fonts["Headings/Extra Large"]
        self.assertEqual(heading.family, "Switzer")
        self.assertEqual(heading.style, "Semibold")
        self.assertEqual(heading.size, 24.0)
        self.assertEqual(heading.weight, 600)
        self.assertEqual(heading.line_height, 32.0)
        self.assertEqual(heading.letter_spacing, -2.0)

        button = theme.fonts["Component/Button"]
        self.assertEqual(button.size, 14.0)
        self.assertEqual(button.weight, 500)

    def test_font_token_supports_literal_size(self) -> None:
        theme = _theme()

        small = theme.fonts["Text/Small"]
        self.assertEqual(small.size, 13.0)
        self.assertEqual(small.style, "Regular")
        self.assertEqual(small.weight, 400)
        self.assertEqual(small.line_height, 20.0)

    def test_effect_tokens_parse_single_and_multi_layer(self) -> None:
        theme = _theme()

        small = theme.effects["General/Shadow Small"]
        self.assertEqual(len(small.shadows), 1)
        first = small.shadows[0]
        self.assertEqual(first.kind, "DROP_SHADOW")
        self.assertAlmostEqual(first.color.a, 13 / 255)
        self.assertEqual((first.offset_x, first.offset_y, first.radius, first.spread), (0.0, 1.0, 3.0, 0.0))

        large = theme.effects["General/Shadow Large"]
        self.assertEqual(len(large.shadows), 2)
        self.assertEqual(
            [(s.offset_y, s.radius, s.spread) for s in large.shadows],
            [(4.0, 6.0, -4.0), (10.0, 15.0, -3.0)],
        )


class ThemeBindingTests(unittest.TestCase):
    def test_color_binding_is_case_insensitive(self) -> None:
        theme = _theme()

        self.assertEqual(theme.color_names_for_hex("#2E343099"), ("Text/text-subtle",))
        self.assertEqual(theme.color_names_for_hex("#262B27"), ("Icon/icon-default", "Text/text-default"))
        self.assertEqual(theme.color_names_for_hex("#262b27"), ("Icon/icon-default", "Text/text-default"))
        self.assertEqual(theme.color_names_for_hex("#123456"), ())

    def test_paint_binds_to_color_token(self) -> None:
        theme = _theme()

        self.assertEqual(theme.color_names_for_paint(_paint("#262b27")), ("Icon/icon-default", "Text/text-default"))
        self.assertEqual(theme.color_names_for_paint(_paint("#2e343099")), ("Text/text-subtle",))

    def test_typography_binds_to_font_token(self) -> None:
        theme = _theme()

        heading = Typography(family="Switzer", weight=600, size=24, line_height_px=32, letter_spacing=-2)
        self.assertEqual(theme.font_names_for_typography(heading), ("Headings/Extra Large",))

        small = Typography(family="Switzer", weight=500, size=12, line_height_px=20, letter_spacing=0)
        self.assertEqual(theme.font_names_for_typography(small), ("Text/Extra Small (500)",))

        missing = Typography(family="Switzer", weight=500, size=15, line_height_px=20, letter_spacing=0)
        self.assertEqual(theme.font_names_for_typography(missing), ())

    def test_typography_without_line_height_does_not_bind(self) -> None:
        theme = _theme()

        percent_only = Typography(family="Switzer", weight=600, size=24, letter_spacing=-2, line_height_percent=100)
        self.assertEqual(theme.font_names_for_typography(percent_only), ())

    def test_shadows_bind_to_effect_token(self) -> None:
        theme = _theme()

        self.assertEqual(
            theme.effect_names_for_shadows([_shadow(4, 6, -4), _shadow(10, 15, -3)]),
            ("General/Shadow Large",),
        )
        self.assertEqual(
            theme.effect_names_for_shadows([_shadow(1, 3, 0)]),
            ("General/Shadow Small",),
        )

    def test_shadow_binding_is_order_and_content_sensitive(self) -> None:
        theme = _theme()

        self.assertEqual(
            theme.effect_names_for_shadows([_shadow(10, 15, -3), _shadow(4, 6, -4)]),
            (),
        )
        self.assertEqual(theme.effect_names_for_shadows([_shadow(4, 6, -4)]), ())
        self.assertEqual(theme.effect_names_for_shadows([]), ())

    def test_number_binding_is_scoped_by_category(self) -> None:
        theme = _theme()

        self.assertEqual(theme.number_names_for_value(8.0, "Radius"), ("Radius/Rounded 0,5rem",))
        self.assertEqual(theme.number_names_for_value(6.0, "Radius"), ("Radius/Rounded Medium",))
        self.assertEqual(theme.number_names_for_value(9999.0, "Radius"), ("Radius/Rounded Full",))
        self.assertEqual(theme.number_names_for_value(6.0, "Padding"), ("Padding/p-1,5",))
        self.assertEqual(theme.number_names_for_value(8.0, "Padding"), ("Padding/p-2",))
        self.assertEqual(theme.number_names_for_value(8.0, "Gap"), ())

    def test_require_and_get_lookup(self) -> None:
        theme = _theme()

        token = theme.require("Padding/p-2")
        self.assertEqual(token.name, "Padding/p-2")
        self.assertEqual(theme.get("Padding/p-2"), token)
        self.assertIsNone(theme.get("Missing/token"))
        with self.assertRaises(FigmaTokenError) as raised:
            theme.require("Missing/token")
        self.assertIn("Missing/token", str(raised.exception))


class ThemeDocumentIntegrationTests(unittest.TestCase):
    def test_bindings_resolve_over_parsed_document(self) -> None:
        theme = _theme()
        document = parse_figma_document(_mini_document())

        frame = document.find_by_id("2388:41817")
        assert frame is not None
        assert frame.corner_radii is not None
        self.assertEqual(theme.number_names_for_value(frame.corner_radii.top_left, "Radius"), ("Radius/Rounded 0,5rem",))
        self.assertEqual(theme.effect_names_for_shadows(frame.effects), ("General/Shadow Large",))

        text = document.find_by_id("2388:41824")
        assert text is not None
        assert text.typography is not None
        self.assertEqual(theme.font_names_for_typography(text.typography), ("Headings/Extra Large",))
        self.assertEqual(theme.color_names_for_paint(text.fills[0]), ("Icon/icon-default", "Text/text-default"))

        canvas = document.canvases()[0]
        self.assertEqual(theme.color_names_for_paint(canvas.background[0]), ("Background/default",))

    def test_number_token_category_uses_first_path_segment(self) -> None:
        theme = _theme()

        self.assertEqual(theme.numbers["Radius/Rounded 0,5rem"].category, "Radius")
        self.assertEqual(theme.numbers["Width/Sidebar Width"].category, "Width")


class ThemeValidationTests(unittest.TestCase):
    def test_non_object_input_raises(self) -> None:
        with self.assertRaises(FigmaTokenError):
            parse_figma_theme(["not", "an", "object"])

    def test_non_string_value_raises(self) -> None:
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme({"Text/bad": 12})
        self.assertIn("Text/bad", str(raised.exception))

    def test_malformed_hex_raises(self) -> None:
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme({"Text/bad": "#zzzzzz"})
        self.assertIn("hex", str(raised.exception).lower())

    def test_unknown_token_reference_raises(self) -> None:
        sheet = _token_sheet()
        sheet["Text/Broken"] = (
            'Font(family: "Fonts/Font Sans", style: Medium, size: Size/Missing, '
            "weight: Weight/Font Medium, lineHeight: Leading/Leading Tight, letterSpacing: 0)"
        )
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme(sheet)
        self.assertIn("Size/Missing", str(raised.exception))

    def test_font_missing_argument_raises(self) -> None:
        sheet = _token_sheet()
        sheet["Text/Broken"] = (
            'Font(family: "Fonts/Font Sans", style: Medium, size: 12, '
            "weight: Weight/Font Medium, letterSpacing: 0)"
        )
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme(sheet)
        self.assertIn("lineHeight", str(raised.exception))

    def test_unclosed_composite_raises(self) -> None:
        sheet = _token_sheet()
        sheet["Text/Broken"] = 'Font(family: "Fonts/Font Sans", style: Medium'
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme(sheet)
        self.assertIn("Text/Broken", str(raised.exception))

    def test_effect_unsupported_kind_raises(self) -> None:
        sheet = _token_sheet()
        sheet["General/Broken"] = "Effect(type: GLOW, color: #0000000D, offset: (0, 1), radius: 3, spread: 0)"
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme(sheet)
        self.assertIn("GLOW", str(raised.exception))

    def test_effect_bad_offset_raises(self) -> None:
        sheet = _token_sheet()
        sheet["General/Broken"] = "Effect(type: DROP_SHADOW, color: #0000000D, offset: (0), radius: 3, spread: 0)"
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme(sheet)
        self.assertIn("offset", str(raised.exception).lower())

    def test_number_reference_to_non_number_token_raises(self) -> None:
        sheet = _token_sheet()
        sheet["Text/Broken"] = (
            'Font(family: "Fonts/Font Sans", style: Medium, size: Fonts/Font Sans, '
            "weight: Weight/Font Medium, lineHeight: Leading/Leading Tight, letterSpacing: 0)"
        )
        with self.assertRaises(FigmaTokenError) as raised:
            parse_figma_theme(sheet)
        self.assertIn("Fonts/Font Sans", str(raised.exception))


def _solid_paint(hex_color: str) -> dict[str, object]:
    return {"type": "SOLID", "visible": True, "opacity": 1.0, "color": _hex_channels(hex_color)}


def _hex_channels(hex_color: str) -> dict[str, float]:
    rgba = _rgba_from_hex(hex_color)
    return {"r": rgba.r, "g": rgba.g, "b": rgba.b, "a": rgba.a}


def _drop_shadow_paint(offset_y: float, radius: float, spread: float) -> dict[str, object]:
    return {
        "type": "DROP_SHADOW",
        "visible": True,
        "color": {"r": 0.0, "g": 0.0, "b": 0.0, "a": 13 / 255},
        "offset": {"x": 0, "y": offset_y},
        "radius": radius,
        "spread": spread,
    }


def _mini_document() -> dict[str, object]:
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
                    "background": [_solid_paint("#fafaf9")],
                    "children": [
                        {
                            "id": "2388:41817",
                            "name": "Main page",
                            "type": "FRAME",
                            "absoluteBoundingBox": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                            "relativeTransform": [[1, 0, 0], [0, 1, 0]],
                            "fills": [_solid_paint("#fafaf9")],
                            "cornerRadius": 8,
                            "effects": [
                                _drop_shadow_paint(4, 6, -4),
                                _drop_shadow_paint(10, 15, -3),
                            ],
                            "children": [
                                {
                                    "id": "2388:41824",
                                    "name": "Welcome fellow, nice to see you. What’s new?",
                                    "type": "TEXT",
                                    "absoluteBoundingBox": {"x": 54, "y": 0, "width": 488, "height": 32},
                                    "relativeTransform": [[1, 0, 54], [0, 1, 0]],
                                    "characters": "Welcome fellow, nice to see you. What’s new?",
                                    "style": {
                                        "fontFamily": "Switzer",
                                        "fontWeight": 600,
                                        "fontSize": 24,
                                        "lineHeightPx": 32,
                                        "letterSpacing": -2,
                                        "textAlignHorizontal": "CENTER",
                                        "textAlignVertical": "CENTER",
                                        "textCase": "ORIGINAL",
                                    },
                                    "fills": [_solid_paint("#262b27")],
                                }
                            ],
                        }
                    ],
                }
            ],
        },
    }


if __name__ == "__main__":
    unittest.main()