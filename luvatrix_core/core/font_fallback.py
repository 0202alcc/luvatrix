"""Per-glyph font fallback for the PIL/FreeType text paths.

Live Mac bug (round 9): the scene text paths load ONE font file per family,
so FreeType draws .notdef (an empty box) for any glyph outside that font's
coverage — playlist names with CJK/emoji/symbols render as "[][]shamu[][]".
There is no Core Text underneath to cascade for us (rasterization is PIL),
so the cascade lives here: a primary font plus a platform-curated list of
fallback font files, picking the first font that actually covers each glyph.

Coverage is detected by comparing a char's rendered mask against the font's
own .notdef rendering (a noncharacter sentinel) — FreeType has no public
charmap API through Pillow. Color bitmap fonts (Apple Color Emoji,
NotoColorEmoji) only load at their native bitmap strikes, so they are loaded
at the strike size and their renders scaled down to the requested px.
"""
from __future__ import annotations

import sys
from pathlib import Path

_SENTINEL = "\uFFFE"  # noncharacter: renders as the font's .notdef

# Bitmap-only color emoji fonts expose discrete strikes; loading at any other
# size raises. Requested size is tried first, then known strikes.
_BITMAP_STRIKES = (20, 32, 40, 48, 64, 96, 109, 128, 160)

_FALLBACK_BASENAMES = {
    "darwin": (
        "applesymbols",      # math brackets, decorative symbols
        "hiraginosans",      # CJK + fullwidth brackets 【】
        "stheiti",
        "arialunicode",
        "arial",
        "helvetica",
        "applecoloremoji",   # bitmap strikes only — last resort
    ),
    "linux": (
        "notosanssymbols2",
        "notosanssymbols",
        "dejavusans",
        "wqymicrohei",
        "notosanscjk",
        "notocoloremoji",    # bitmap strikes only — last resort
    ),
}


def _norm(text: str) -> str:
    return text.lower().replace(" ", "").replace("-", "").replace("_", "")


def _font_dirs() -> list[Path]:
    import os

    py_packages_dir = Path(__file__).resolve().parents[2]
    dirs = [
        Path(item)
        for item in os.getenv("LUVATRIX_FONT_DIRS", "").split(os.pathsep)
        if item.strip()
    ]
    dirs.extend([py_packages_dir / "luvatrix_assets" / "fonts", py_packages_dir / "assets" / "fonts"])
    for entry in sys.path:
        if entry:
            dirs.append(Path(entry) / "luvatrix_assets" / "fonts")
    dirs.extend([
        Path.home() / "Library/Fonts",
        Path("/Library/Fonts"),
        Path("/System/Library/Fonts"),
        Path("/System/Library/Fonts/Supplemental"),
        Path("/usr/share/fonts"),
        Path("/usr/local/share/fonts"),
    ])
    return dirs


_FALLBACK_PATHS_CACHE: list[str] | None = None


def fallback_font_paths() -> list[str]:
    """Curated cascade of fallback font files that exist on this host."""
    global _FALLBACK_PATHS_CACHE
    if _FALLBACK_PATHS_CACHE is not None:
        return list(_FALLBACK_PATHS_CACHE)
    candidates: list[Path] = []
    for base in _font_dirs():
        if base.exists():
            for ext in ("*.ttf", "*.otf", "*.ttc"):
                candidates.extend(base.rglob(ext))
    platform = "darwin" if sys.platform == "darwin" else "linux"
    ordered: list[str] = []
    for pattern in _FALLBACK_BASENAMES[platform]:
        for path in candidates:
            if pattern in _norm(path.name) or pattern in _norm(path.stem):
                ordered.append(str(path))
                break
    _FALLBACK_PATHS_CACHE = ordered
    return list(ordered)


class ChainFont:
    """One font in the chain, measured in REQUESTED px units.

    ``scale_down`` is 1.0 for outline fonts loaded at the requested size. For
    bitmap-strike fonts (color emoji) it is strike/requested: the PIL font is
    bigger than requested, so metrics divide by it and renders are scaled.
    """

    def __init__(self, pil_font, *, scale_down: float = 1.0) -> None:
        self.pil = pil_font
        self.scale_down = float(scale_down)
        self._notdef = bytes(pil_font.getmask(_SENTINEL))
        self._cover_cache: dict[str, bool] = {}

    def covers(self, ch: str) -> bool:
        cached = self._cover_cache.get(ch)
        if cached is None:
            cached = bytes(self.pil.getmask(ch)) != self._notdef
            self._cover_cache[ch] = cached
        return cached

    def getlength(self, text: str) -> float:
        return float(self.pil.getlength(text)) / self.scale_down

    def getbbox(self, ch: str) -> tuple[float, float, float, float]:
        left, top, right, bottom = self.pil.getbbox(ch)
        f = self.scale_down
        return (left / f, top / f, right / f, bottom / f)

    def getmetrics(self) -> tuple[float, float]:
        ascent, descent = self.pil.getmetrics()
        return (ascent / self.scale_down, descent / self.scale_down)

    def draw_text(self, image, x: float, y: float, text: str, *, fill: int = 255) -> None:
        from PIL import Image, ImageDraw

        if self.scale_down == 1.0:
            ImageDraw.Draw(image).text((x, y), text, fill=fill, font=self.pil)
            return
        for ch in text:
            self.draw_char(image, x, y, ch)
            x += self.getlength(ch)

    def draw_char(self, image, x: float, y: float, ch: str, *, fill: int = 255) -> None:
        """Draw ``ch`` at the PIL text origin (x, y), in requested px units."""
        from PIL import Image, ImageDraw

        if self.scale_down == 1.0:
            ImageDraw.Draw(image).text((x, y), ch, fill=fill, font=self.pil)
            return
        left, top, right, bottom = self.pil.getbbox(ch)
        w = max(1, int(right - left))
        h = max(1, int(bottom - top))
        tmp = Image.new("L", (w, h), 0)
        ImageDraw.Draw(tmp).text((-left, -top), ch, fill=fill, font=self.pil)
        f = self.scale_down
        tmp = tmp.resize((max(1, round(w / f)), max(1, round(h / f))), Image.Resampling.LANCZOS)
        image.paste(tmp, (round(x + left / f), round(y + top / f)), tmp)


# ---------------------------------------------------------------------------
# Variable-font weight instancing (React parity).
#
# The React reference loads ONE variable file per family and asks for any
# weight through its `wght` axis (drive-next `app/layout.tsx`:
# `localFont({ src: [{ path: '.../Switzer-Variable.woff2', weight: '100 900' }] })`).
# Resolution here picks a font FILE by name per weight, which is right for a
# static family and inert for a variable one: a variable face carries no
# weight token in its name, so every requested weight landed on the same file
# and drew that file's DEFAULT instance.
#
# These helpers keep the axis policy pure (no PIL import) so the per-glyph
# chain and the placement goldens stay testable without font bytes.
# ---------------------------------------------------------------------------

_AXIS_NAME_WEIGHT = "weight"
_AXIS_TAG_WEIGHT = "wght"


def _axis_field(axis, field: str) -> float:
    """One numeric axis field from a PIL axis descriptor (dict) or any
    object exposing the same attribute."""
    value = axis.get(field) if isinstance(axis, dict) else getattr(axis, field, None)
    return float(value)


def _axis_name(axis) -> str:
    """The axis name, lower-cased: PIL reports `b'Weight'`, and OpenType
    exposes the same axis as the `wght` tag."""
    raw = axis.get("name") if isinstance(axis, dict) else getattr(axis, "name", None)
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    return str(raw or "").strip().lower()


def _weight_axis_index(axes: list) -> int | None:
    """Position of the weight axis, matching either spelling."""
    for index, axis in enumerate(axes):
        if _axis_name(axis) in (_AXIS_NAME_WEIGHT, _AXIS_TAG_WEIGHT):
            return index
    return None


def variation_axis_values(axes, weight: int) -> list[float] | None:
    """Coordinates to instance a variable face at, or None to leave it alone.

    ``None`` means "no weight axis to drive", which is every static font —
    those keep the historical per-file weight policy untouched. Coordinates
    are positional: PIL applies them against the font's own declared axis
    order, so every axis contributes its default and only the weight slot
    takes the request. The request is clamped into the range the face
    declares (a wght 200-700 file cannot render 900), and a non-positive
    request means "the axis default" rather than the minimum.
    """
    if not axes:
        return None
    declared = list(axes)
    index = _weight_axis_index(declared)
    if index is None:
        return None
    axis = declared[index]
    if weight and int(weight) > 0:
        instance = min(
            max(float(int(weight)), _axis_field(axis, "minimum")),
            _axis_field(axis, "maximum"),
        )
    else:
        instance = _axis_field(axis, "default")
    return [
        instance if axis_index == index else _axis_field(other, "default")
        for axis_index, other in enumerate(declared)
    ]


def _instance_weight_axis(font, weight: int) -> None:
    """Drive the loaded face's weight axis, if it has one.

    Probing a static face is expected to fail (FreeType raises on
    `get_variation_axes` for a font with no `fvar` table), so the whole
    probe is best-effort: a face that cannot be instanced keeps the loaded
    file exactly as before.
    """
    if not weight:
        return
    try:
        coords = variation_axis_values(font.get_variation_axes(), int(weight))
        if coords is None:
            return
        font.set_variation_by_axes(coords)
    except Exception:
        return


def _load_chain_font(font_path: str, size_px: float, *, weight: int = 0) -> ChainFont | None:
    """Load a font at the requested px, falling back to a native bitmap
    strike (scaled down) when the font is bitmap-only (color emoji).

    ``weight`` instances a variable face's `wght` axis; ``0`` leaves the
    loaded default (the historical behavior, and what the fallback cascade
    uses — a fallback is there for glyph coverage, not for styling)."""
    from PIL import ImageFont

    size = max(1, int(round(size_px)))
    try:
        font = ImageFont.truetype(font_path, size=size)
    except Exception:
        font = None
    if font is not None:
        _instance_weight_axis(font, weight)
        return ChainFont(font)
    for strike in _BITMAP_STRIKES:
        if strike <= size:
            continue
        try:
            font = ImageFont.truetype(font_path, size=strike)
        except Exception:
            continue
        _instance_weight_axis(font, weight)
        return ChainFont(font, scale_down=strike / float(size))
    return None


class FontChain:
    def __init__(self, primary: ChainFont, fallbacks: list[ChainFont]) -> None:
        self.primary = primary
        self._fonts = [primary, *fallbacks]
        self._pick_cache: dict[str, ChainFont] = {}

    def font_for(self, ch: str) -> ChainFont:
        """First font covering the glyph; whitespace and total-misses stay on
        the primary (a visible .notdef box beats a silent gap)."""
        pick = self._pick_cache.get(ch)
        if pick is not None:
            return pick
        if ch.isspace():
            pick = self.primary
        else:
            pick = self.primary
            for font in self._fonts:
                if font.covers(ch):
                    pick = font
                    break
        self._pick_cache[ch] = pick
        return pick


_CHAIN_CACHE: dict[tuple[str, int], FontChain] = {}


def get_font_chain(font_family: str, size_px: float, weight: int = 400) -> FontChain:
    """Primary font for ``font_family`` (+ weight) + this host's fallback cascade."""
    from luvatrix_core.core.ui_frame_renderer import _load_font, _resolve_system_font_path

    key = (font_family, max(1, int(round(size_px))), int(weight))
    chain = _CHAIN_CACHE.get(key)
    if chain is not None:
        return chain
    primary_path = _resolve_system_font_path(font_family, weight)
    primary = _load_chain_font(primary_path, size_px, weight=weight)
    if primary is None:
        # Keep the historical last-resort behavior (PIL default / fallback font).
        primary = ChainFont(_load_font(primary_path, size_px))
    fallbacks = []
    for path in fallback_font_paths():
        if primary_path and Path(path) == Path(primary_path):
            continue
        cfont = _load_chain_font(path, size_px)
        if cfont is not None:
            fallbacks.append(cfont)
    chain = FontChain(primary, fallbacks)
    if len(_CHAIN_CACHE) > 32:
        _CHAIN_CACHE.pop(next(iter(_CHAIN_CACHE)))
    _CHAIN_CACHE[key] = chain
    return chain


def _is_default_ignorable(ch: str) -> bool:
    """Default-ignorable chars (format controls + variation selectors) have
    no visible glyph in any chain font — the .notdef policy would draw a box
    (live bug: "🌶️[]beepboop", the box being U+FE0F after the pepper). They
    render invisible/zero-width instead. Proper cluster shaping (ZWJ emoji,
    VS16 presentation) is HarfBuzz territory, out of scope for v1."""
    import unicodedata

    if unicodedata.category(ch) == "Cf":
        return True
    cp = ord(ch)
    return 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF


def split_runs(chain: FontChain, text: str) -> list[tuple[ChainFont, str]]:
    """Group consecutive chars by their covering font for run drawing.
    Default-ignorable chars are dropped (invisible, zero advance)."""
    runs: list[tuple[ChainFont, str]] = []
    for ch in text:
        if _is_default_ignorable(ch):
            continue
        font = chain.font_for(ch)
        if runs and runs[-1][0] is font:
            runs[-1] = (font, runs[-1][1] + ch)
        else:
            runs.append((font, ch))
    return runs


def measure_runs(runs: list[tuple[ChainFont, str]]) -> tuple[float, float, float]:
    """(width, ascent, descent) of the run list, baselines aligned."""
    width = sum(font.getlength(text) for font, text in runs)
    ascent = max((font.getmetrics()[0] for font, _ in runs), default=1.0)
    descent = max((font.getmetrics()[1] for font, _ in runs), default=0.0)
    return (width, ascent, descent)


def draw_runs(image, x: float, y: float, runs: list[tuple[ChainFont, str]], *, fill: int = 255) -> None:
    """Draw runs at (x, y) with baselines aligned to the tallest ascent."""
    ascent_max = max((font.getmetrics()[0] for font, _ in runs), default=0.0)
    pen = x
    for font, text in runs:
        run_y = y + (ascent_max - font.getmetrics()[0])
        font.draw_text(image, pen, run_y, text, fill=fill)
        pen += font.getlength(text)


# ---------------------------------------------------------------------------
# NATIVE-02 (figma-native plan): the shared placement/weight model.
#
# Pure functions, importable on every platform (no PIL/numpy at module scope):
# weight-hinted file selection rides get_font_chain's ``weight`` parameter,
# and the half-leading placement math below is the #411 Figma model the CPU
# rasterizer implements (scene_rasterizer._text_mask_for_node) and the Metal
# scene targets must match. tests/test_font_fallback.py pins the goldens and
# guards drift against the CPU reference.
# ---------------------------------------------------------------------------

_FONT_LINE_METRICS_CACHE: dict[str, tuple[float, float]] = {}


def font_line_metrics(font_path: str) -> tuple[float, float]:
    """(ascent_em, line_height_em) from the font's own hhea/head tables.

    Figma positions baselines with half-leading over the font's natural
    line height (ascent - descent + lineGap), which PIL's rounded
    ascent/descent metrics cannot express. Parses the sfnt tables directly
    (no extra dependency); falls back to conservative defaults.
    """
    cached = _FONT_LINE_METRICS_CACHE.get(font_path)
    if cached is not None:
        return cached
    metrics = (1.0, 1.25)
    try:
        import struct

        with open(font_path, "rb") as handle:
            data = handle.read()
        num_tables = struct.unpack(">H", data[4:6])[0]
        tables: dict[str, tuple[int, int]] = {}
        for index in range(num_tables):
            entry = data[12 + 16 * index : 12 + 16 * index + 16]
            tables[entry[:4].decode("latin-1")] = struct.unpack(">II", entry[8:16])
        head_offset = tables["head"][0]
        units_per_em = struct.unpack(">H", data[head_offset + 18 : head_offset + 20])[0]
        hhea_offset = tables["hhea"][0]
        ascent, descent, gap = struct.unpack(">hhh", data[hhea_offset + 4 : hhea_offset + 10])
        metrics = (ascent / units_per_em, (ascent - descent + gap) / units_per_em)
    except Exception:
        metrics = (1.0, 1.25)
    _FONT_LINE_METRICS_CACHE[font_path] = metrics
    return metrics


def resolve_line_height(line_height_px: float | None, font_size_px: float) -> float:
    """Explicit line height, else the 1.2x font-size default."""
    return float(line_height_px or 0.0) or float(font_size_px) * 1.2


def _align_origin(x: float, align: str, box: float, size: float) -> float:
    """Line-area x after horizontal alignment inside the box."""
    if align == "CENTER" and box > 0:
        return x + (box - size) / 2.0
    if align == "RIGHT" and box > 0:
        return x + box - size
    return x


def _align_area_top(y: float, align: str, box: float, line_count: int, line_height: float) -> float:
    """Line-area top after vertical alignment inside the box."""
    if align == "CENTER" and box > 0:
        return y + (box - int(line_count) * float(line_height)) / 2.0
    if align == "BOTTOM" and box > 0:
        return y + box - int(line_count) * float(line_height)
    return y


def line_area_origin(
    *,
    x: float,
    y: float,
    align_horizontal: str,
    align_vertical: str,
    box_width_px: float | None,
    box_height_px: float | None,
    line_width: float,
    line_height: float,
    line_count: int,
) -> tuple[float, float]:
    """Top-left of the aligned line area inside the declared box.

    LEFT/TOP (or no box) keeps the node position; CENTER/RIGHT and
    CENTER/BOTTOM offset the whole line area inside the box.
    """
    return (
        _align_origin(float(x), align_horizontal, float(box_width_px or 0.0), float(line_width)),
        _align_area_top(float(y), align_vertical, float(box_height_px or 0.0), int(line_count), float(line_height)),
    )


def half_leading_baseline(
    area_top: float,
    *,
    line_height: float,
    font_line_height_em: float,
    font_ascent_em: float,
    font_size_px: float,
) -> float:
    """Figma half-leading baseline: area_top + (line_height - the font's own
    line height)/2 + the font's ascent."""
    font_h = float(font_line_height_em) * float(font_size_px)
    return float(area_top) + (float(line_height) - font_h) / 2.0 + float(font_ascent_em) * float(font_size_px)


def placed_ink_origin(
    *,
    x: float,
    y: float,
    align_horizontal: str,
    align_vertical: str,
    box_width_px: float | None,
    box_height_px: float | None,
    line_width: float,
    line_height: float,
    line_count: int,
    ascent: float,
    ink_left: float,
    ink_top: float,
    font_ascent_em: float,
    font_line_height_em: float,
    font_size_px: float,
) -> tuple[float, float]:
    """Top-left of the ink-cropped text mask (the #411 placement model).

    Boxed text aligns the line area inside the box and sets the first
    baseline with half-leading over the font's own line height; unboxed text
    keeps the historical behavior of placing the ink's top-left at the node
    position. All inputs and the result share one unit system (logical or
    scaled px — the caller divides by its scale).
    """
    if box_width_px is None and box_height_px is None:
        return (float(x), float(y))
    origin_x, area_top = line_area_origin(
        x=x,
        y=y,
        align_horizontal=align_horizontal,
        align_vertical=align_vertical,
        box_width_px=box_width_px,
        box_height_px=box_height_px,
        line_width=line_width,
        line_height=line_height,
        line_count=line_count,
    )
    baseline0 = half_leading_baseline(
        area_top,
        line_height=line_height,
        font_line_height_em=font_line_height_em,
        font_ascent_em=font_ascent_em,
        font_size_px=font_size_px,
    )
    return (origin_x + float(ink_left), baseline0 - (float(ascent) - float(ink_top)))
