"""Typed token theme for Figma variable exports.

Parses the flat `name -> value` variable export (as produced by the
Nomic Platform design system snapshot) into a typed registry and binds
tokens onto the figma-1 document model values at render time.

Token kinds:

- Colors: 6- or 8-digit hex strings; the 8-digit form carries alpha
  (e.g. ``#2e343099``).
- Numbers: spacing, paddings, gaps, radii, widths/heights, sizes,
  weights, leadings, border widths (``0.5`` etc.).
- Strings: font family names and other text values (empty allowed).
- Composite ``Font(...)`` tokens: Switzer typography with nested token
  references for family/size/weight/lineHeight and literal numbers
  (including negative letter spacing).
- Composite ``Effect(...)`` tokens: one or more shadow layers separated
  by ``; ``.

Binding is the render-time lookup direction: given a document-model
value (a solid paint, a typography, a shadow stack, a corner radius),
return the token names it binds to. Hex comparisons are
case-insensitive: the document model emits UPPERCASE hex while token
values are lowercase, so both sides normalize before comparing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .figma_document import RGBA, ShadowEffect, SolidPaint, Typography

__all__ = [
    "ColorToken",
    "EffectToken",
    "FigmaTheme",
    "FigmaToken",
    "FigmaTokenError",
    "FontToken",
    "NumberToken",
    "StringToken",
    "parse_figma_theme",
]


class FigmaTokenError(ValueError):
    """Raised when a variable export cannot be parsed or a token resolved."""

    def __init__(self, token_name: str, message: str) -> None:
        self.token_name = token_name
        super().__init__(f"{token_name}: {message}" if token_name else message)


_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_SHADOW_KINDS = frozenset({"DROP_SHADOW", "INNER_SHADOW"})


@dataclass(frozen=True)
class ColorToken:
    name: str
    hex_color: str
    rgba: RGBA


@dataclass(frozen=True)
class NumberToken:
    name: str
    value: float

    @property
    def category(self) -> str:
        """Token category: the first path segment of the name."""
        return self.name.split("/", 1)[0]


@dataclass(frozen=True)
class StringToken:
    name: str
    value: str


@dataclass(frozen=True)
class FontToken:
    name: str
    family: str
    style: str
    size: float
    weight: int
    line_height: float
    letter_spacing: float


@dataclass(frozen=True)
class EffectToken:
    name: str
    shadows: tuple[ShadowEffect, ...]


FigmaToken = ColorToken | NumberToken | StringToken | FontToken | EffectToken


@dataclass(frozen=True)
class FigmaTheme:
    """Registry of parsed tokens plus render-time binding helpers."""

    tokens: Mapping[str, FigmaToken]
    colors: Mapping[str, ColorToken]
    numbers: Mapping[str, NumberToken]
    strings: Mapping[str, StringToken]
    fonts: Mapping[str, FontToken]
    effects: Mapping[str, EffectToken]

    def get(self, name: str) -> FigmaToken | None:
        return self.tokens.get(name)

    def require(self, name: str) -> FigmaToken:
        token = self.tokens.get(name)
        if token is None:
            raise FigmaTokenError(name, "unknown token")
        return token

    def color_names_for_hex(self, hex_color: str) -> tuple[str, ...]:
        """Token names bound to a hex color, compared case-insensitively."""
        normalized = _normalized_hex(hex_color)
        return tuple(
            sorted(
                token.name
                for token in self.colors.values()
                if _normalized_hex(token.hex_color) == normalized
            )
        )

    def color_names_for_paint(self, paint: SolidPaint) -> tuple[str, ...]:
        return self.color_names_for_hex(paint.hex_color)

    def number_names_for_value(self, value: float, category: str) -> tuple[str, ...]:
        """Token names in a category (e.g. ``Radius``) bound to a number."""
        return tuple(
            sorted(
                token.name
                for token in self.numbers.values()
                if token.category == category and token.value == float(value)
            )
        )

    def font_names_for_typography(self, typography: Typography | None) -> tuple[str, ...]:
        """Token names bound to a document-model typography.

        Fonts only bind when the typography carries an absolute line
        height; percent-based line heights have no token equivalent.
        """
        if typography is None or typography.line_height_px is None:
            return ()
        return tuple(
            sorted(
                font.name
                for font in self.fonts.values()
                if font.family == typography.family
                and font.size == typography.size
                and font.weight == typography.weight
                and font.line_height == typography.line_height_px
                and font.letter_spacing == typography.letter_spacing
            )
        )

    def effect_names_for_shadows(
        self, shadows: Sequence[ShadowEffect]
    ) -> tuple[str, ...]:
        """Token names bound to an ordered shadow stack (order-sensitive)."""
        stack = tuple(shadows)
        if not stack:
            return ()
        return tuple(
            sorted(
                effect.name
                for effect in self.effects.values()
                if len(effect.shadows) == len(stack)
                and all(
                    _shadow_matches(spec, actual)
                    for spec, actual in zip(effect.shadows, stack)
                )
            )
        )


def parse_figma_theme(data: Any) -> FigmaTheme:
    """Parse and validate a flat token-name -> value-string export."""
    if not isinstance(data, Mapping):
        raise FigmaTokenError("", "variable export must be a JSON object")

    colors: dict[str, ColorToken] = {}
    numbers: dict[str, NumberToken] = {}
    strings: dict[str, StringToken] = {}
    composites: list[tuple[str, str]] = []

    for name, raw in data.items():
        if not isinstance(name, str) or not name:
            raise FigmaTokenError(str(name), "token name must be a non-empty string")
        if not isinstance(raw, str):
            raise FigmaTokenError(name, "token value must be a string")
        value = raw.strip()
        if value.startswith("#"):
            colors[name] = ColorToken(name=name, hex_color=value, rgba=_parse_hex(value, name))
        elif value.startswith("Font(") or value.startswith("Effect("):
            composites.append((name, value))
        elif _NUMBER_RE.fullmatch(value):
            numbers[name] = NumberToken(name=name, value=float(value))
        else:
            strings[name] = StringToken(name=name, value=value)

    registry: dict[str, ColorToken | NumberToken | StringToken] = {}
    registry.update(colors)
    registry.update(numbers)
    registry.update(strings)

    fonts: dict[str, FontToken] = {}
    effects: dict[str, EffectToken] = {}
    for name, value in composites:
        if value.startswith("Font("):
            fonts[name] = _parse_font_token(name, value, registry)
        else:
            effects[name] = _parse_effect_token(name, value, registry)

    tokens: dict[str, FigmaToken] = {}
    tokens.update(registry)
    tokens.update(fonts)
    tokens.update(effects)

    return FigmaTheme(
        tokens=tokens,
        colors=colors,
        numbers=numbers,
        strings=strings,
        fonts=fonts,
        effects=effects,
    )


def _parse_hex(value: str, token_name: str) -> RGBA:
    if not _HEX_RE.match(value):
        raise FigmaTokenError(token_name, f"`{value}` is not a valid 6- or 8-digit hex color")
    raw = value[1:]
    alpha = int(raw[6:8], 16) / 255.0 if len(raw) == 8 else 1.0
    return RGBA(
        r=int(raw[0:2], 16) / 255.0,
        g=int(raw[2:4], 16) / 255.0,
        b=int(raw[4:6], 16) / 255.0,
        a=alpha,
    )


def _normalized_hex(hex_color: str) -> str:
    raw = hex_color.lstrip("#").lower()
    if len(raw) == 6:
        raw += "ff"
    return f"#{raw}"


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


def _split_top_level(inner: str) -> list[str]:
    """Split composite arguments on commas outside parens and quotes."""
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    in_quotes = False
    for char in inner:
        if in_quotes:
            current.append(char)
            if char == '"':
                in_quotes = False
        elif char == '"':
            in_quotes = True
            current.append(char)
        elif char == "(":
            depth += 1
            current.append(char)
        elif char == ")":
            depth -= 1
            current.append(char)
        elif char == "," and depth == 0:
            part = "".join(current).strip()
            if part:
                parts.append(part)
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _composite_args(kind: str, token_name: str, value: str) -> dict[str, str]:
    prefix = f"{kind}("
    if not value.startswith(prefix) or not value.endswith(")"):
        raise FigmaTokenError(token_name, f"malformed `{prefix}...)` value")
    inner = value[len(prefix) : -1]
    args: dict[str, str] = {}
    for part in _split_top_level(inner):
        key, separator, raw_value = part.partition(":")
        if not separator:
            raise FigmaTokenError(token_name, f"malformed argument `{part}`")
        key = key.strip()
        if key in args:
            raise FigmaTokenError(token_name, f"duplicate argument `{key}`")
        args[key] = raw_value.strip()
    return args


def _require_args(
    args: dict[str, str],
    expected: frozenset[str],
    token_name: str,
) -> None:
    for key in sorted(expected):
        if key not in args:
            raise FigmaTokenError(token_name, f"missing `{key}` argument")
    for key in args:
        if key not in expected:
            raise FigmaTokenError(token_name, f"unknown argument `{key}`")


def _resolve_number(
    value: str,
    registry: Mapping[str, ColorToken | NumberToken | StringToken],
    token_name: str,
    field: str,
) -> float:
    reference = value.strip()
    if reference in registry:
        token = registry[reference]
        if not isinstance(token, NumberToken):
            raise FigmaTokenError(
                token_name, f"`{field}` references non-numeric token `{reference}`"
            )
        return token.value
    if _NUMBER_RE.fullmatch(reference):
        return float(reference)
    raise FigmaTokenError(
        token_name, f"`{field}` value `{reference}` is neither a token reference nor a number"
    )


def _resolve_family(
    value: str,
    registry: Mapping[str, ColorToken | NumberToken | StringToken],
    token_name: str,
) -> str:
    family = _strip_quotes(value.strip())
    if family in registry:
        token = registry[family]
        if not isinstance(token, StringToken):
            raise FigmaTokenError(
                token_name, f"`family` references non-string token `{family}`"
            )
        return token.value
    if not family:
        raise FigmaTokenError(token_name, "`family` must not be empty")
    return family


def _parse_font_token(
    name: str,
    value: str,
    registry: Mapping[str, ColorToken | NumberToken | StringToken],
) -> FontToken:
    args = _composite_args("Font", name, value)
    _require_args(
        args,
        frozenset({"family", "style", "size", "weight", "lineHeight", "letterSpacing"}),
        name,
    )
    style = _strip_quotes(args["style"].strip())
    if not style:
        raise FigmaTokenError(name, "`style` must not be empty")
    size = _resolve_number(args["size"], registry, name, "size")
    if size <= 0:
        raise FigmaTokenError(name, "`size` must be a positive number")
    weight = int(round(_resolve_number(args["weight"], registry, name, "weight")))
    if weight <= 0:
        raise FigmaTokenError(name, "`weight` must be a positive number")
    line_height = _resolve_number(args["lineHeight"], registry, name, "lineHeight")
    if line_height < 0:
        raise FigmaTokenError(name, "`lineHeight` must be a non-negative number")
    return FontToken(
        name=name,
        family=_resolve_family(args["family"], registry, name),
        style=style,
        size=size,
        weight=weight,
        line_height=line_height,
        letter_spacing=_resolve_number(args["letterSpacing"], registry, name, "letterSpacing"),
    )


def _parse_effect_token(
    name: str,
    value: str,
    registry: Mapping[str, ColorToken | NumberToken | StringToken],
) -> EffectToken:
    segments = [segment.strip() for segment in value.split(";")]
    if any(not segment for segment in segments):
        raise FigmaTokenError(name, "empty effect layer in composite value")
    shadows: list[ShadowEffect] = []
    for segment in segments:
        args = _composite_args("Effect", name, segment)
        _require_args(
            args,
            frozenset({"type", "color", "offset", "radius", "spread"}),
            name,
        )
        kind = args["type"].strip()
        if kind not in _SHADOW_KINDS:
            raise FigmaTokenError(name, f"unsupported effect type `{kind}`")
        offset_raw = args["offset"].strip()
        if not (offset_raw.startswith("(") and offset_raw.endswith(")")):
            raise FigmaTokenError(name, "`offset` must be an (x, y) pair")
        offset_parts = [part.strip() for part in offset_raw[1:-1].split(",")]
        if len(offset_parts) != 2 or not all(
            _NUMBER_RE.fullmatch(part) for part in offset_parts
        ):
            raise FigmaTokenError(name, "`offset` must be an (x, y) pair")
        radius = _resolve_number(args["radius"], registry, name, "radius")
        if radius < 0:
            raise FigmaTokenError(name, "`radius` must be a non-negative number")
        shadows.append(
            ShadowEffect(
                kind=kind,
                color=_parse_hex(args["color"], name),
                offset_x=float(offset_parts[0]),
                offset_y=float(offset_parts[1]),
                radius=radius,
                spread=_resolve_number(args["spread"], registry, name, "spread"),
                visible=True,
            )
        )
    return EffectToken(name=name, shadows=tuple(shadows))


def _shadow_matches(spec: ShadowEffect, actual: ShadowEffect) -> bool:
    return (
        spec.kind == actual.kind
        and spec.color == actual.color
        and spec.offset_x == actual.offset_x
        and spec.offset_y == actual.offset_y
        and spec.radius == actual.radius
        and spec.spread == actual.spread
    )