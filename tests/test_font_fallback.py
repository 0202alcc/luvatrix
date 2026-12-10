"""Per-glyph font fallback (round 9).

Live Mac bug (Alec's library): playlist names with emoji/special chars render
as empty boxes — "[][]shamu[][]" — because the PIL/FreeType text paths load
ONE font file and FreeType draws .notdef for anything outside its coverage.
The fix is a font-file cascade (the PIL equivalent of a Core Text cascade
list): pick the first font that actually covers each glyph, and only render
.notdef when NO font in the chain covers it.
"""
from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from luvatrix_core.core import font_fallback as ff

DEJAVU_MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
WQY_CJK = "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"
NOTO_EMOJI = "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"

needs_dejavu = pytest.mark.skipif(not os.path.exists(DEJAVU_MONO), reason="DejaVuSansMono missing")
needs_wqy = pytest.mark.skipif(not os.path.exists(WQY_CJK), reason="wqy-microhei missing")
needs_noto_emoji = pytest.mark.skipif(not os.path.exists(NOTO_EMOJI), reason="NotoColorEmoji missing")


DEJAVU_SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
needs_dejavu_sans = pytest.mark.skipif(not os.path.exists(DEJAVU_SANS), reason="DejaVuSans missing")


class TestFamilyResolution:
    """Round 15 (found via measure_text on Linux): `_resolve_system_font_path`
    ran a legacy all-mono fallback chain for ANY unmatched family, so a
    proportional request like Helvetica Neue resolved to
    DejaVuSansMono-BoldOblique — every string measured and rendered at a
    fixed advance, and in a display face at that."""

    @needs_dejavu_sans
    def test_proportional_family_never_resolves_to_mono(self):
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        path = _resolve_system_font_path("Helvetica Neue")
        name = os.path.basename(path).lower()
        assert "mono" not in name, f"proportional request resolved to a mono font: {path}"
        assert "bold" not in name and "oblique" not in name and "italic" not in name, \
            f"regular face must be preferred over display variants: {path}"

    @needs_dejavu
    def test_mono_family_still_resolves_to_mono_regular(self):
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        path = _resolve_system_font_path("Menlo")
        name = os.path.basename(path).lower()
        assert "mono" in name or "comic" in name, f"mono request lost its mono fallback: {path}"
        assert "bold" not in name and "oblique" not in name and "italic" not in name, \
            f"regular face must be preferred over display variants: {path}"

    @needs_dejavu
    def test_empty_family_keeps_legacy_mono_default(self):
        from luvatrix_core.core.ui_frame_renderer import _resolve_system_font_path

        name = os.path.basename(_resolve_system_font_path("")).lower()
        assert "mono" in name or "comic" in name, f"default family drifted off mono: {name}"


@needs_dejavu
@needs_wqy
class TestFontChainSelection:
    def _chain(self, size: float = 26.0) -> ff.FontChain:
        primary = ff._load_chain_font(DEJAVU_MONO, size)
        cjk = ff._load_chain_font(WQY_CJK, size)
        assert primary is not None and cjk is not None
        return ff.FontChain(primary, [cjk])

    def test_primary_wins_for_covered_ascii(self):
        chain = self._chain()
        assert chain.font_for("A") is chain.primary
        assert chain.font_for(" ") is chain.primary  # whitespace never falls back

    def test_cjk_char_falls_back_to_covering_font(self):
        """The '[][]shamu[][]' case: DejaVuSansMono has no CJK, wqy does."""
        chain = self._chain()
        pick = chain.font_for("中")
        assert pick is not chain.primary
        assert pick.getlength("中") > 0

    def test_notdef_policy_when_nothing_covers(self):
        """A char no font in the chain covers renders the PRIMARY's .notdef —
        a visible tofu box beats a silent gap (and matches the old behavior
        as a last resort)."""
        chain = self._chain()
        assert chain.font_for("\U0010FFFE") is chain.primary

    def test_split_runs_groups_consecutive_chars_by_font(self):
        chain = self._chain()
        runs = ff.split_runs(chain, "ab中cd")
        assert [text for _, text in runs] == ["ab", "中", "cd"]
        assert runs[0][0] is chain.primary and runs[2][0] is chain.primary
        assert runs[1][0] is not chain.primary

    def test_default_ignorables_are_dropped_not_tofu(self):
        """Alec's live library on ae7fcc2: "🌶️[]beepboop" — the box after the
        pepper is U+FE0F VARIATION SELECTOR-16. Default-ignorable format
        chars (category Cf + variation selectors) have no visible glyph in
        any chain font, so the .notdef policy drew a box. They must render
        INVISIBLE (zero-width), never tofu."""
        chain = self._chain()
        runs = ff.split_runs(chain, "ab\ufe0fcd")
        assert [text for _, text in runs] == ["abcd"], "VS16 drops out of the runs"
        runs_zwj = ff.split_runs(chain, "a\u200db")
        assert [text for _, text in runs_zwj] == ["ab"], "ZWJ drops out of the runs"
        width_with = sum(font.getlength(text) for font, text in runs)
        width_without = chain.primary.getlength("abcd")
        assert width_with == width_without, "dropped chars contribute zero advance"

    def test_raster_ignores_variation_selectors(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.platform.macos import metal_scene_target as mst

        plain = TextNode("中", x=0, y=0, font_family="DejaVu Sans Mono",
                         font_size_px=26, color_rgba=(255, 255, 255, 255))
        with_vs = TextNode("中\ufe0f", x=0, y=0, font_family="DejaVu Sans Mono",
                           font_size_px=26, color_rgba=(255, 255, 255, 255))
        img_plain, _plain_ox, _plain_oy = mst._rasterize_text_node(plain, scale=1.0)
        img_vs, _vs_ox, _vs_oy = mst._rasterize_text_node(with_vs, scale=1.0)
        assert img_plain is not None and img_vs is not None
        assert img_vs.tobytes() == img_plain.tobytes(), \
            "a trailing variation selector must not add a tofu box"


@needs_noto_emoji
class TestBitmapStrikeFonts:
    def test_color_emoji_font_loads_at_native_strike_scaled_down(self):
        """NotoColorEmoji only offers a 109px strike — loading it at 13px
        raises 'invalid pixel size'. The chain must load the native strike
        and scale renders down, or emoji stay tofu on macOS too (Apple Color
        Emoji is likewise bitmap-only)."""
        cfont = ff._load_chain_font(NOTO_EMOJI, 13.0)
        assert cfont is not None
        assert cfont.scale_down > 1.0, "expected a strike-size font marked for downscaling"
        assert cfont.covers("\U0001F525")
        length = cfont.getlength("\U0001F525")
        assert 8.0 <= length <= 30.0, f"advance should be in requested-px units, got {length}"

    def test_bitmap_font_getmetrics_in_requested_units(self):
        cfont = ff._load_chain_font(NOTO_EMOJI, 13.0)
        assert cfont is not None
        ascent, descent = cfont.getmetrics()
        assert ascent <= 30.0, f"metrics must be scaled to requested px, got {ascent}"


@needs_dejavu
@needs_wqy
class TestRasterIntegration:
    """Integration through the real render paths (family resolution → chain →
    pixels). Pre-fix these render the sentinel's .notdef box for every char."""

    def test_metal_text_raster_uses_fallback_ink_for_cjk(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.platform.macos import metal_scene_target as mst

        node = TextNode("中", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        tofu = TextNode("\uFFFE", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        img, _ox, _oy = mst._rasterize_text_node(node, scale=1.0)
        box, _box_ox, _box_oy = mst._rasterize_text_node(tofu, scale=1.0)
        assert img is not None and box is not None
        assert img[:, :, 3].sum() > 0, "CJK glyph should have ink"
        assert img.tobytes() != box.tobytes(), "CJK glyph must not render as the .notdef box"

    def test_headless_rasterizer_uses_fallback_ink_for_cjk(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.core.scene_rasterizer import _text_mask_for_node

        node = TextNode("中", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        tofu = TextNode("\uFFFE", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        mode, mask, _, _ = _text_mask_for_node(node, 1.0, 1.0)
        t_mode, t_mask, _, _ = _text_mask_for_node(tofu, 1.0, 1.0)
        assert mode == "blend" and t_mode == "blend"
        assert mask.sum() > 0
        assert mask.tobytes() != t_mask.tobytes()


@needs_dejavu
@needs_noto_emoji
class TestEmojiRasterIntegration:
    def test_metal_text_raster_renders_emoji_not_tofu(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.platform.macos import metal_scene_target as mst

        node = TextNode("\U0001F525", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        tofu = TextNode("\uFFFE", x=0, y=0, font_family="DejaVu Sans Mono",
                        font_size_px=26, color_rgba=(255, 255, 255, 255))
        img, _ox, _oy = mst._rasterize_text_node(node, scale=1.0)
        box, _box_ox, _box_oy = mst._rasterize_text_node(tofu, scale=1.0)
        assert img is not None and box is not None
        assert img[:, :, 3].sum() > 0, "emoji glyph should have ink"
        assert img.tobytes() != box.tobytes(), "emoji must not render as the .notdef box"


# ---------------------------------------------------------------------------
# NATIVE-02 (figma-native plan): shared placement/weight math. The Metal
# scene targets must place text with the same weight-hinted font files and
# Figma half-leading box placement as the CPU raster; these goldens pin the
# numbers (the same probe values as tests/test_figma_scene.py) so the
# native targets cannot drift.
# ---------------------------------------------------------------------------


class TestFontLineMetrics:
    """Shared sfnt line metrics (ascent_em, line_height_em) — the basis of
    half-leading placement. Must stay identical to the CPU raster's parser
    (drift guard) and keep the documented conservative fallback."""

    def test_matches_scene_rasterizer_reference(self):
        from luvatrix_core.core.scene_rasterizer import _font_line_metrics

        font = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Phosphor.ttf"
        assert ff.font_line_metrics(str(font)) == _font_line_metrics(str(font))

    def test_falls_back_to_conservative_defaults(self):
        assert ff.font_line_metrics("/does/not/exist.ttf") == (1.0, 1.25)

    def test_metrics_are_sane_for_a_bundled_font(self):
        font = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Phosphor.ttf"
        ascent_em, line_height_em = ff.font_line_metrics(str(font))
        assert 0.3 < ascent_em < 3.0
        assert 0.3 < line_height_em < 4.0


class TestWeightHintedChainSelection:
    """The shared chain resolves weight-hinted font files (LUVATRIX_FONT_DIRS
    first, then the app asset dirs) — the same probe as
    test_figma_scene.test_font_weight_resolves_weight_hinted_files, through
    the entry point the Metal targets use."""

    def test_weight_400_resolves_regular_and_700_resolves_bold(self):
        import shutil
        import tempfile

        with tempfile.TemporaryDirectory() as raw_dir:
            font_dir = Path(raw_dir)
            source = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "Phosphor.ttf"
            regular = font_dir / "ParityFamily-Regular.ttf"
            bold = font_dir / "ParityFamily-Bold.ttf"
            shutil.copyfile(source, regular)
            shutil.copyfile(source, bold)

            with mock.patch.dict(os.environ, {"LUVATRIX_FONT_DIRS": str(font_dir)}):
                ff._CHAIN_CACHE.clear()
                chain_regular = ff.get_font_chain("ParityFamily", 24, weight=400)
                chain_bold = ff.get_font_chain("ParityFamily", 24, weight=700)
                ff._CHAIN_CACHE.clear()

            assert Path(chain_regular.primary.pil.path).name == "ParityFamily-Regular.ttf"
            assert Path(chain_bold.primary.pil.path).name == "ParityFamily-Bold.ttf"


class TestHalfLeadingPlacement:
    """The #411 placement model as pure functions (Linux-runnable goldens)."""

    def test_resolve_line_height_prefers_explicit_value(self):
        assert ff.resolve_line_height(32.0, 24.0) == 32.0

    def test_resolve_line_height_defaults_to_1_2x_font_size(self):
        assert ff.resolve_line_height(None, 24.0) == pytest.approx(28.8)

    def test_line_area_origin_centers_inside_box(self):
        origin = ff.line_area_origin(
            x=20.0,
            y=40.0,
            align_horizontal="CENTER",
            align_vertical="CENTER",
            box_width_px=300.0,
            box_height_px=60.0,
            line_width=45.0,
            line_height=32.0,
            line_count=1,
        )
        assert origin == (20.0 + (300.0 - 45.0) / 2.0, 40.0 + (60.0 - 32.0) / 2.0)

    def test_line_area_origin_right_and_bottom_align_to_far_edges(self):
        origin = ff.line_area_origin(
            x=20.0,
            y=40.0,
            align_horizontal="RIGHT",
            align_vertical="BOTTOM",
            box_width_px=300.0,
            box_height_px=60.0,
            line_width=45.0,
            line_height=32.0,
            line_count=1,
        )
        assert origin == (20.0 + 300.0 - 45.0, 40.0 + 60.0 - 32.0)

    def test_line_area_origin_left_top_is_node_position(self):
        origin = ff.line_area_origin(
            x=20.0,
            y=40.0,
            align_horizontal="LEFT",
            align_vertical="TOP",
            box_width_px=None,
            box_height_px=None,
            line_width=45.0,
            line_height=32.0,
            line_count=1,
        )
        assert origin == (20.0, 40.0)

    def test_half_leading_baseline_golden(self):
        # The probe arithmetic: baseline = area_top + (line - font_line)/2
        # + ascent, with area_top = 40 + (60-32)/2 = 54, font 24px, line 32px,
        # font line height 1.32em, ascent 0.979em.
        baseline = ff.half_leading_baseline(
            54.0,
            line_height=32.0,
            font_line_height_em=1.32,
            font_ascent_em=0.979,
            font_size_px=24.0,
        )
        assert abs(baseline - 77.656) < 0.001

    def test_placed_ink_origin_for_boxed_centered_text(self):
        paste = ff.placed_ink_origin(
            x=20.0,
            y=40.0,
            align_horizontal="CENTER",
            align_vertical="CENTER",
            box_width_px=300.0,
            box_height_px=60.0,
            line_width=45.0,
            line_height=32.0,
            line_count=1,
            ascent=23.0,
            ink_left=2.0,
            ink_top=1.0,
            font_ascent_em=0.979,
            font_line_height_em=1.32,
            font_size_px=24.0,
        )
        # origin_x = 147.5; baseline = 77.656; paste = (origin_x + ink_left,
        # baseline - (ascent - ink_top)) = (149.5, 55.656).
        assert paste[0] == pytest.approx(149.5)
        assert paste[1] == pytest.approx(55.656)

    def test_placed_ink_origin_without_box_is_node_position(self):
        paste = ff.placed_ink_origin(
            x=20.0,
            y=40.0,
            align_horizontal="LEFT",
            align_vertical="TOP",
            box_width_px=None,
            box_height_px=None,
            line_width=45.0,
            line_height=32.0,
            line_count=1,
            ascent=23.0,
            ink_left=2.0,
            ink_top=1.0,
            font_ascent_em=0.979,
            font_line_height_em=1.32,
            font_size_px=24.0,
        )
        assert paste == (20.0, 40.0)


@needs_dejavu
class TestBoxedPlacementMatchesCpuReference:
    """Drift guard: the CPU reference raster's boxed-text placement matches
    the probe bands the pure model encodes (same numbers as the
    test_figma_scene centering probes)."""

    KW = dict(font_family="DejaVu Sans Mono", font_size_px=24.0,
              color_rgba=(0, 0, 0, 255), line_height_px=32.0)

    def test_centered_box_places_ink_in_probe_bands(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.core.scene_rasterizer import _text_mask_for_node

        node = TextNode(
            "WW", x=20, y=40,
            align_horizontal="CENTER", align_vertical="CENTER",
            box_width_px=300.0, box_height_px=60.0, **self.KW,
        )
        mode, _mask, paste_x, paste_y = _text_mask_for_node(node, 1.0, 1.0)
        assert mode == "blend"
        # Horizontal probe: centered ink left lands between 110 and 160.
        assert 110 < paste_x < 160
        # Vertical probe: half-leading cap ink top between 55 and 75.
        assert 55 < paste_y < 75

    def test_top_left_box_pins_ink_to_the_node_corner(self):
        from luvatrix_core.core.scene_graph import TextNode
        from luvatrix_core.core.scene_rasterizer import _text_mask_for_node

        node = TextNode(
            "WW", x=20, y=40,
            align_horizontal="LEFT", align_vertical="TOP",
            box_width_px=300.0, box_height_px=60.0, **self.KW,
        )
        mode, _mask, paste_x, paste_y = _text_mask_for_node(node, 1.0, 1.0)
        assert mode == "blend"
        # Left ink starts at the node x (the probe asserted exactly 20 via
        # raster pixels); the ink top sits in the TOP probe band.
        assert 19 <= paste_x <= 22
        assert 43 < paste_y < 52
